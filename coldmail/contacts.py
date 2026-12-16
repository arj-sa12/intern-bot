"""Email extraction from text/HTML/PDF and matching an address to a specific person."""

from __future__ import annotations

import html
import io
import logging
import re
from dataclasses import dataclass

from .textutil import ascii_fold

log = logging.getLogger("coldmail.contacts")

try:
    from pypdf import PdfReader
except ImportError:  # optional dependency
    PdfReader = None

GENERIC_LOCALS = {
    "info", "contact", "office", "admin", "administration", "admissions", "webmaster", "web", "support", "help",
    "noreply", "no-reply", "donotreply", "editor", "editorial", "editors", "journal", "press", "media", "news",
    "hr", "jobs", "careers", "secretary", "secretariat", "sekretariat", "enquiries", "inquiries", "enquiry",
    "inquiry", "dept", "department", "reception", "postmaster", "abuse", "privacy", "dpo", "library", "it",
    "helpdesk", "service", "students", "international", "phd", "postdoc", "lab", "group", "team", "hello",
}
FILE_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "bmp", "tif", "tiff", "pdf", "css", "js", "json", "xml",
             "html", "htm", "php", "asp", "aspx", "mp4", "zip", "ico"}
FREEMAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "qq.com",
            "163.com", "126.com", "gmx.de", "gmx.net", "gmx.co.uk", "web.de", "icloud.com", "protonmail.com",
            "proton.me", "foxmail.com", "sina.com", "yandex.ru", "mail.ru", "aol.com", "naver.com"}
SECOND_LEVEL = {"ac", "edu", "co", "gov", "org", "net", "com", "res", "govt", "nic"}
PARTICLES = {"van", "von", "der", "den", "de", "del", "della", "di", "da", "du", "la", "le", "dos", "das",
             "ter", "ten", "bin", "al", "el", "st"}

EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9][A-Za-z0-9._%+-]{0,63})@((?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24})(?![A-Za-z0-9-])"
)
GROUPED_RE = re.compile(r"\{([^{}@]{1,300})\}\s?@\s?((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24})")
ACCEPT_SCORE = 5


def deobfuscate(text: str) -> str:
    t = html.unescape(text or "")
    t = re.sub(r"\s*[\[\(\{<]\s*(?:at|AT|At)\s*[\]\)\}>]\s*", "@", t)
    t = re.sub(r"\s*[\[\(\{<]\s*(?:dot|DOT|Dot)\s*[\]\)\}>]\s*", ".", t)
    t = re.sub(r"(?<=[A-Za-z0-9])\s+AT\s+(?=[A-Za-z0-9])", "@", t)
    t = re.sub(r"(?<=[A-Za-z0-9])\s+DOT\s+(?=[A-Za-z0-9])", ".", t)
    t = re.sub(r"@\s*\n\s*", "@", t)
    return t


def valid_email(email: str) -> bool:
    local, _, domain = email.partition("@")
    if not local or not domain or ".." in email or local.startswith(".") or local.endswith("."):
        return False
    if local.lower() in GENERIC_LOCALS or "noreply" in local.lower():
        return False
    tld = domain.rsplit(".", 1)[-1].lower()
    if tld in FILE_TLDS or not tld.isalpha():
        return False
    return not domain.lower().endswith(("example.com", "example.org", "domain.com", "email.com"))


def extract_emails(text: str) -> list[str]:
    t = deobfuscate(text)
    found: list[str] = []
    for match in GROUPED_RE.finditer(t):
        for local in re.split(r"[,;|\s]+", match.group(1)):
            local = local.strip()
            if local:
                found.append(f"{local}@{match.group(2)}")
    for local, domain in EMAIL_RE.findall(t):
        found.append(f"{local}@{domain}")
    out = []
    for email in found:
        email = email.strip(".").lower()
        if valid_email(email) and email not in out:
            out.append(email)
    return out


def emails_from_links(links: list[str]) -> list[str]:
    out = []
    for href in links:
        if href.lower().startswith("mailto:"):
            address = href[7:].split("?")[0]
            out.extend(extract_emails(address))
    return out


def pdf_first_pages_text(data: bytes, pages: int = 2) -> str:
    if PdfReader is None or not data.startswith(b"%PDF"):
        return ""
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:pages])
    except Exception as err:  # pypdf raises many exception types on odd files
        log.debug("could not read PDF: %s", err)
        return ""


def registrable_domain(domain: str) -> str:
    labels = domain.lower().strip(".").split(".")
    if len(labels) >= 3 and labels[-2] in SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def same_org(domain: str, org_domains: set[str]) -> bool:
    reg = registrable_domain(domain)
    return any(reg == registrable_domain(d) for d in org_domains if d)


@dataclass
class NameParts:
    first: str
    last: str
    last_variants: set[str]
    initials: str


def name_parts(full_name: str) -> NameParts:
    s = ascii_fold(full_name).lower()
    s = re.sub(r"\b(prof|professor|dr|phd|md|mr|ms|mrs|sir)\b\.?", " ", s)
    if "," in s:
        last, _, first = s.partition(",")
        s = f"{first} {last}"
    tokens = re.findall(r"[a-z][a-z'-]*", s)
    tokens = [t for t in tokens if len(t) > 1 or t in PARTICLES]
    if not tokens:
        return NameParts("", "", set(), "")
    i = len(tokens) - 1
    while i > 0 and tokens[i - 1] in PARTICLES:
        i -= 1
    last_tokens = tokens[i:] if i > 0 else tokens[-1:]
    first = tokens[0] if len(tokens) > 1 else ""
    last = re.sub(r"[^a-z]", "", last_tokens[-1])
    variants = {last, re.sub(r"[^a-z]", "", "".join(last_tokens))}
    for piece in re.split(r"[-']", last_tokens[-1]):
        piece = re.sub(r"[^a-z]", "", piece)
        if len(piece) >= 3:
            variants.add(piece)
    initials = "".join(t[0] for t in tokens if t not in PARTICLES)
    return NameParts(re.sub(r"[^a-z]", "", first), last, {v for v in variants if v}, initials)


def score_email(email: str, parts: NameParts, org_domains: set[str]) -> int:
    local, _, domain = email.partition("@")
    l = re.sub(r"[^a-z]", "", ascii_fold(local).lower())
    if not l or not parts.last:
        return 0
    score = 0
    long_lasts = [v for v in parts.last_variants if len(v) >= 3]
    first = parts.first
    if any(v in l for v in long_lasts):
        score += 4
    elif len(parts.last) <= 2 and first:
        combos = {first + parts.last, parts.last + first, first[0] + parts.last, parts.last + first[0]}
        if l in combos or l.startswith(first + parts.last) or l.startswith(parts.last + first):
            score += 5
    if first and len(first) >= 3 and first in l:
        score += 2
    elif first and any(l.startswith(first[0] + v) or l == v + first[0] for v in long_lasts):
        score += 2
    if len(parts.initials) >= 2 and l == parts.initials:
        score += 4
    if org_domains and same_org(domain, org_domains):
        score += 2
    if domain.lower() in FREEMAIL:
        score -= 1
    return score


STUDENT_MAIL = re.compile(r"^(?:e|u|my|stud|student|students|alumni)\.", re.IGNORECASE)


def mismatch(email: str, full_name: str) -> str:
    """Why an address that carries the family name is still not this person's ('' if none): a student mailbox
    (ding0159@e.ntu.edu.sg, kept from someone's PhD), or a different given name before the family name
    (an-qi.qiu@ for Weibao Qiu). Initials and middle names count as the person's own."""
    local, _, domain = email.lower().partition("@")
    if STUDENT_MAIL.match(domain):
        return f"{domain} is a student mailbox"
    words = re.findall(r"[a-z][a-z'-]*", ascii_fold(full_name).lower())
    parts = name_parts(full_name)
    given = [w for w in words if w not in parts.last_variants and w not in PARTICLES]
    pieces = [x for w in given for x in re.split(r"[-']", w) if x]  # "yen-ting" -> yen, ting
    names = set(pieces) | {w.replace("-", "").replace("'", "") for w in given}
    initials = "".join(x[0] for x in pieces)
    tokens = [t for t in re.split(r"[._-]+", ascii_fold(local)) if t]
    if not names or not any(t in parts.last_variants for t in tokens):
        return ""
    for token in tokens[:next(i for i, t in enumerate(tokens) if t in parts.last_variants)]:
        if len(token) < 2 or not token.isalpha() or token in initials:  # oj.martin for Olivier J. F. Martin
            continue
        if not any(g.startswith(token) or token.startswith(g) for g in names if len(g) > 1):
            return f"'{token}' is not {full_name}'s given name"
    return ""


# Words PDF text extraction glues onto the address that follows them ("Lewis and nslewis@caltech.edu" comes out as
# "andnslewis@caltech.edu"), longest first.
GLUED_WORDS = ("correspondence", "contact", "e-mail", "email", "mail", "and", "or", "to")


def unglue(email: str, full_name: str) -> str:
    """The address without a word glued onto its front, when what is left still carries the person's family name and
    the word is not the start of one of their names (andrew.smith@ stays for Andrew Smith)."""
    local, _, domain = email.partition("@")
    low = ascii_fold(local).lower()
    words = re.findall(r"[a-z][a-z'-]*", ascii_fold(full_name).lower())
    lasts = [v for v in name_parts(full_name).last_variants if len(v) >= 3]
    for glue in GLUED_WORDS:
        rest = low[len(glue):]
        # glued text runs straight on (mail.zhang@ is a real address, not "mail" + "zhang")
        if not low.startswith(glue) or len(rest) < 3 or not rest[0].isalpha() or any(w.startswith(glue) for w in words):
            continue
        if any(v in re.sub(r"[^a-z]", "", rest) for v in lasts):
            return f"{local[len(glue):]}@{domain}"
        break
    return email


def acceptable(score: int, email: str, parts: NameParts) -> bool:
    if score >= ACCEPT_SCORE:
        return True
    domain = email.partition("@")[2].lower()
    distinctive = max((len(v) for v in parts.last_variants), default=0) >= 5
    return score >= 4 and distinctive and domain not in FREEMAIL


def domain_of_url(url: str | None) -> str:
    if not url:
        return ""
    match = re.match(r"^[a-z]+://([^/:?#]+)", url.strip().lower())
    host = match.group(1) if match else ""
    return host[4:] if host.startswith("www.") else host
