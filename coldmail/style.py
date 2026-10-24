"""Deterministic checks that keep emails human-sounding, professional and free of weak points.

The writer and editor agents get the same rules in their prompts; this module catches what the
models still miss, and `sanitize` fixes the purely mechanical issues (dashes, curly quotes).
"""

from __future__ import annotations

import re

from .textutil import keywords, sentences, word_count

# Phrases that make an email read as machine-written or as flattery (matched as whole words).
BANNED_PHRASES = [
    "i hope this email finds you well", "i hope this message finds you well", "hope you are doing well",
    "i am writing to express", "i am writing to inquire", "i'm writing to express", "i am reaching out",
    "i'm reaching out", "allow me to introduce", "my name is",
    "delve", "delving", "groundbreaking", "ground-breaking", "cutting-edge", "cutting edge",
    "state-of-the-art", "esteemed", "renowned", "distinguished", "world-class", "pioneering", "trailblazing",
    "deeply impressed", "truly impressed", "very impressed", "impressive", "impressed by",
    "fascinated", "fascinating", "intrigued", "intriguing", "captivated", "inspiring", "inspired me",
    "admire", "admiration", "remarkable", "commendable", "exceptional work", "outstanding work",
    "resonate", "resonated", "resonates", "passionate", "passion for", "thrilled", "excited to",
    "eager to", "keen interest", "keenly interested", "deep interest", "profound interest",
    "aligns perfectly", "align perfectly", "aligns closely", "aligns well", "aligned with my",
    "perfect fit", "ideal fit", "great fit", "strong fit", "unique opportunity", "invaluable",
    "leverage", "leveraging", "synergy", "tapestry", "testament", "pivotal", "paramount",
    "in today's", "ever-evolving", "rapidly evolving", "realm", "navigate", "navigating",
    "foster", "fostering", "embark", "journey", "furthermore", "moreover", "additionally,",
    "in conclusion", "honored", "honoured", "humbly", "at the forefront", "game-changer", "game changer",
    "seamless", "seamlessly", "meticulous", "nuanced", "holistic", "spearhead", "elevate", "empower",
    "unlock", "harness", "harnessing", "showcase", "underscore", "underscores", "intricate",
    "multifaceted", "vibrant", "profound", "notably", "valuable insights", "contribute meaningfully",
    "meaningful contribution", "make a meaningful", "look forward to the possibility",
    "please do not hesitate", "don't hesitate", "do not hesitate", "at your earliest convenience",
    "i am confident that", "i'm confident that", "would be a great asset", "strong foundation",
    "solid foundation", "skill set", "skillset", "deep understanding", "revert back", "do the needful",
    "kindly revert", "not only", "it's not just", "it is not just", "fast-paced", "dynamic team",
    # stock lines seen in earlier drafts
    "might funding", "external fellowships or host programmes", "external fellowships or host programs",
    "thank you for considering my request", "drawing on", "pre-captured", "stood out to me", "caught my attention",
    "caught my eye", "piqued", "particularly interested", "i am particularly", "i'm particularly",
    "deeply interested", "deeply appreciate", "genuinely", "truly", "i believe", "this aligns",
    "aligns with my", "align with my",
]
_BANNED_RES = [(p, re.compile(r"(?<![a-z])" + re.escape(p) + r"(?![a-z])")) for p in BANNED_PHRASES]

# Mentions of weak points or grades, which must never appear in an email.
WEAKNESS_PATTERNS = [
    r"\bc?gpa\b", r"\bmy (?:grades?|marks|scores?)\b", r"\([ABC][+-]?\)", r"\bgrade (?:of |in )?[ABC][+-]?\b",
    r"\bno (?:prior |formal )?(?:research|publications?|papers?)\b", r"\bi (?:currently )?lack\b",
    r"\bmy lack\b", r"\black of (?:experience|background|exposure|publications|research)\b",
    r"\blimited (?:experience|exposure|background)\b", r"\bbeginner\b", r"\bnovice\b",
    r"\bnot (?:yet )?taken\b", r"\bhaven't (?:yet )?(?:taken|done|had)\b",
    r"\bhave not (?:yet )?(?:taken|done|had)\b", r"\bmy weak", r"\bweakness", r"\bapologi[sz]e\b",
    r"\bsorry\b", r"\bdespite (?:my|not|having)\b", r"\balthough i (?:have not|haven't|do not|don't)\b",
]

OPENERS_TO_AVOID = ("dear ", "hi ", "hello ", "greetings", "i hope", "i am writing", "my name is")
CLOSERS = ("best regards", "kind regards", "warm regards", "regards", "sincerely", "thanks and regards",
           "thank you,", "yours truly", "yours faithfully", "yours sincerely", "best,", "cheers")

DASH_CHARS = "—–‒―−"
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")
_MONTH_RE = "|".join(m.title() for m in MONTHS)


def sanitize(text: str) -> str:
    """Fix mechanical tells: curly quotes, dashes, ellipses, stray whitespace."""
    t = text or ""
    t = t.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    t = t.replace("…", "...").replace(" ", " ").replace("​", "")
    # ranges such as "May–July" or "8 - 10 weeks" read naturally with "to"
    t = re.sub(rf"\b({_MONTH_RE}|\d+)\s*(?:[{DASH_CHARS}]|\s-\s|--)\s*({_MONTH_RE}|\d+)\b", r"\1 to \2", t)
    t = re.sub(rf"\s*[{DASH_CHARS}]\s*", ", ", t)
    t = re.sub(r"\s+--\s+", ", ", t)
    t = re.sub(r"(?<=\w) - (?=\w)", ", ", t)
    t = re.sub(r",\s*,", ",", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" +([,.;:?])", r"\1", t)
    t = "\n".join(line.strip() for line in t.splitlines())
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _looks_like_signature(line: str, first_name: str) -> bool:
    low = line.strip().lower()
    if not low:
        return True
    if low.startswith(CLOSERS):
        return True
    if word_count(low) > 8:
        return False
    return (bool(first_name) and low.startswith(first_name)) or low.startswith(("b.tech", "iit delhi", "indian institute"))


_GREETING_LINE = re.compile(r"^(?:dear|hi|hello|greetings)\b[^.!?]{0,60}[,:]?$|^subject:", re.IGNORECASE)


def strip_greeting_and_signoff(body: str, sender_name: str) -> str:
    lines = [ln.rstrip() for ln in (body or "").strip().splitlines()]
    while lines and (not lines[0].strip() or _GREETING_LINE.match(lines[0].strip())):
        lines.pop(0)
    first_name = sender_name.lower().split()[0] if sender_name.strip() else ""
    while lines and _looks_like_signature(lines[-1], first_name):
        lines.pop()
    return "\n".join(lines).strip()


REVIEWER_QUESTION = re.compile(
    r"\b(?:how|to what extent)\s+(?:sensitive|robust|did you|do you|well did|much did|was the|were the|does the|is the)\b[^?]{0,200}\?",
    re.IGNORECASE)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9/+.%-]*", (text or "").lower())


def copied_phrases(body: str, profile_text: str, n: int = 8) -> list[str]:
    """Runs of n or more words copied verbatim from the profile (resume lines read as templated)."""
    if not profile_text:
        return []
    prof = _words(profile_text)
    grams = {" ".join(prof[i:i + n]) for i in range(len(prof) - n + 1)}
    words = _words(body)
    hits = []
    for i in range(len(words) - n + 1):
        gram = " ".join(words[i:i + n])
        if gram in grams and not any(gram in h for h in hits):
            hits.append(gram)
    return hits


def repeated_lines(body: str, other_lines: list[str] | None) -> list[str]:
    """Sentences that match or nearly match lines already used in other emails this run."""
    if not other_lines:
        return []
    others = [set(_words(o)) for o in other_lines if len(_words(o)) >= 6]
    hits = []
    for sent in sentences(body):
        ws = set(_words(sent))
        if len(ws) < 6:
            continue
        for other in others:
            if len(ws & other) / len(ws | other) >= 0.7:
                hits.append(sent)
                break
    return hits


def lint(subject: str, body: str, *, min_words: int, max_words: int, availability: str,
         paper_title: str, mention_cv: bool, profile_text: str = "",
         other_lines: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Returns (hard_issues, soft_issues). Hard issues block a draft; soft ones are only noted."""
    hard: list[str] = []
    soft: list[str] = []
    text = f"{subject}\n{body}"
    low = text.lower()

    if re.search(r'"[^"]{40,}"', body):
        hard.append("do not quote the paper's title; refer to it with a short description in your own words")
    question = REVIEWER_QUESTION.search(body)
    if question:
        hard.append(f"reviewer-style question ({question.group(0)[:80]}); drop it or ask like a curious student")
    copied = copied_phrases(body, profile_text)
    if copied:
        hard.append("copied word for word from the profile, rephrase in your own words: " + "; ".join(f"'{c}'" for c in copied[:3]))
    repeated = repeated_lines(body, other_lines)
    if repeated:
        hard.append("same as a line in another email today, rewrite it: " + "; ".join(f"'{r[:80]}'" for r in repeated[:3]))
    if subject.lower().startswith("summer 2027 internship on"):
        soft.append("subject follows the old template; vary it")

    if any(ch in text for ch in DASH_CHARS) or re.search(r"(?<=\w) - (?=\w)|\s--\s", text):
        hard.append("uses a dash (em/en dash or ' - '); use commas, full stops or brackets instead")
    found = sorted({p for p, rx in _BANNED_RES if rx.search(low)})
    if found:
        hard.append("remove these phrases: " + "; ".join(found))
    if any(re.search(p, body, flags=re.IGNORECASE) for p in WEAKNESS_PATTERNS):
        hard.append("mentions grades or weak points; remove them completely")
    if "!" in text:
        hard.append("remove exclamation marks")
    if re.search(r"\[[^\]]*\]|\{[^}]*\}|\bTODO\b|\bXXX*\b", text):
        hard.append("contains a placeholder or bracketed template text")
    if re.search(r"^\s*(?:[-*•]|\d+[.)])\s", body, flags=re.MULTILINE) or "**" in body or "##" in body:
        hard.append("uses bullets, numbering or markdown; write plain paragraphs")
    if body.lower().lstrip().startswith(OPENERS_TO_AVOID):
        hard.append("body must not start with a greeting or a stock opener")
    if re.search(r"\n\s*(?:best regards|kind regards|warm regards|sincerely|regards)\b", body.lower()):
        hard.append("body must not include a sign-off")
    if re.search(r"[\U0001F300-\U0001FAFF☀-➿]", text):
        hard.append("remove emojis")

    n = word_count(body)
    if n < int(min_words * 0.85) or n > int(max_words * 1.15):
        hard.append(f"body has {n} words; it must be {min_words} to {max_words}")
    elif n < min_words or n > max_words:
        soft.append(f"body has {n} words (target {min_words} to {max_words})")

    months = [m for m in MONTHS if re.search(rf"\b{m}\b", availability.lower())]
    if months and not all(re.search(rf"\b{m}\b", low) for m in months):
        hard.append(f"must state the internship window ({availability})")
    if mention_cv and not re.search(r"\b(?:cv|resume|résumé)\b", low):
        hard.append("must say the CV is attached")

    title_terms = {t for t in keywords(paper_title) if len(t) >= 5}
    if title_terms and len(title_terms & keywords(body)) < min(2, len(title_terms)):
        hard.append("must clearly name the paper or its specific topic")

    if ";" in body:
        soft.append("avoid semicolons")
    sents = sentences(body)
    long_ones = [s for s in sents if word_count(s) > 32]
    if long_ones:
        soft.append(f"{len(long_ones)} sentence(s) over 32 words; split them")
    if sents:
        i_starts = sum(1 for s in sents if re.match(r"(?:I|I'm|I've|I'd|My)\b", s))
        if i_starts / len(sents) > 0.6:
            soft.append("too many sentences start with I or My; vary the openings")
    paragraphs = [p for p in re.split(r"\n\s*\n", body.strip()) if p.strip()]
    if len(paragraphs) < 2 or len(paragraphs) > 5:
        soft.append(f"{len(paragraphs)} paragraph(s); aim for 3 or 4 short ones")

    if not subject.strip():
        hard.append("subject is empty")
    elif word_count(subject) > 13:
        hard.append(f"subject has {word_count(subject)} words; keep it under 12")
    if subject.isupper():
        hard.append("subject must not be in capitals")
    return hard, soft
