"""Contact finder: the PI's email and homepage, from the cheapest reliable source first (no LLM).

Order: affiliation strings on the paper -> ORCID public record -> Europe PMC full text ->
open-access PDF of the paper -> the PI's own corresponding-author papers -> Semantic Scholar
homepage (if keyed) -> web search for the profile page -> the homepage itself.
An address is used only if it clearly matches the PI's name (see contacts.score_email).
"""

from __future__ import annotations

import logging
import re

from .. import contacts as cx
from ..models import Candidate, Contact
from ..net import Http, HttpError, NetworkError, TooLarge
from ..sources import OpenAlex, SemanticScholar
from ..textutil import html_to_text, norm_name
from ..websearch import WebSearch

log = logging.getLogger("coldmail.contact")

SKIP_DOMAINS = (
    "researchgate.net", "linkedin.com", "scholar.google", "twitter.com", "x.com", "facebook.com", "wikipedia.org",
    "semanticscholar.org", "orcid.org", "dblp.org", "academia.edu", "ieee.org", "sciencedirect.com",
    "springer.com", "mdpi.com", "pubmed.ncbi", "ncbi.nlm.nih.gov", "nature.com", "wiley.com", "youtube.com",
    "instagram.com", "github.com", "arxiv.org", "doi.org", "europepmc.org", "frontiersin.org", "tandfonline.com",
    "researcher.life", "loop.frontiersin", "rocketreach", "zoominfo", "contactout", "signalhire", "lusha",
)
PROFILE_HINTS = ("people", "person", "staff", "team", "faculty", "profile", "profil", "members", "~", "group",
                 "lab", "homepage", "research", "personen", "mitarbeiter")


class ContactFinder:
    def __init__(self, cfg, http: Http, openalex: OpenAlex, websearch: WebSearch, s2: SemanticScholar | None):
        self.cfg = cfg
        self.http = http
        self.oa = openalex
        self.web = websearch
        self.s2 = s2

    def find(self, cand: Candidate) -> Contact:
        pi = cand.pi
        parts = cx.name_parts(pi.name)
        inst = self.oa.institution(pi.institution.id) if pi.institution.id else {}
        org_domains = {cx.domain_of_url(inst.get("homepage_url"))} - {""}
        contact = Contact()
        best: tuple[int, str, str, str] | None = None  # score, email, source, evidence url

        def consider(emails, source, url, bonus=0):
            nonlocal best
            for email in emails:
                email = cx.unglue(email, pi.name)
                if cx.mismatch(email, pi.name):
                    continue
                if source == "homepage" and org_domains and not cx.same_org(email.partition("@")[2], org_domains):
                    continue  # a web page found by search can belong to someone else with the same name
                score = cx.score_email(email, parts, org_domains) + bonus
                if cx.acceptable(score, email, parts) and (best is None or score > best[0]):
                    best = (score, email, source, url)

        def strong() -> bool:
            return best is not None and best[0] >= 7

        # 1. affiliation strings attached to this author on the paper
        affs = " ; ".join(pi.raw_affiliations)
        if affs:
            contact.tried.append("affiliations")
            consider(cx.extract_emails(affs), "paper affiliation", cand.paper.link(), bonus=1)

        # 2. ORCID public record
        homepages: list[str] = []
        if self.cfg.use_orcid and pi.orcid and not strong():
            contact.tried.append("orcid")
            emails, urls = self._orcid(pi.orcid)
            consider(emails, "ORCID", f"https://orcid.org/{pi.orcid}", bonus=2)
            homepages += [u for u in urls if not any(d in u.lower() for d in SKIP_DOMAINS)]

        # 3. Europe PMC full text (open-access biomedical papers list the corresponding email)
        if cand.paper.pmcid and not strong():
            contact.tried.append("europe pmc")
            consider(self._epmc_emails(cand.paper.pmcid), "Europe PMC full text",
                     f"https://europepmc.org/article/PMC/{cand.paper.pmcid}")

        # 3a. open-access PDF of the paper (corresponding-author emails live on page 1)
        tried_pdfs: set[str] = set()
        if not strong() and cx.PdfReader is not None:
            for url in self._pdf_order(cand.paper.pdf_urls)[:2]:
                contact.tried.append("pdf")
                tried_pdfs.add(url)
                text = self._pdf_text(url)
                if text:
                    consider(cx.extract_emails(text), "paper PDF", url)
                if strong():
                    break

        # 3b. the PI's own papers as corresponding author (Europe PMC full text, then PDFs)
        if not best and pi.openalex_id:
            contact.tried.append("own papers")
            urls, pmcids = self.oa.corresponding_sources(pi.openalex_id)
            for pmcid in pmcids[:2]:
                consider(self._epmc_emails(pmcid), "PI's own paper (Europe PMC)",
                         f"https://europepmc.org/article/PMC/{pmcid}", bonus=1)
                if best:
                    break
            if not best and cx.PdfReader is not None:
                for url in [u for u in self._pdf_order(urls) if u not in tried_pdfs][:2]:
                    text = self._pdf_text(url)
                    if text:
                        consider(cx.extract_emails(text), "PI's own paper PDF", url, bonus=1)
                    if best:
                        break

        # 4. Semantic Scholar author homepage
        if self.s2 and not best:
            url = self.s2.homepage(cand.paper.doi, pi.name)
            if url:
                homepages.append(url)

        # 5. web search for the profile page
        if self.web.enabled and (not best or not homepages):
            contact.tried.append("web search")
            homepages += self._search_profiles(pi.name, pi.institution.name, org_domains)
            if not best and not homepages:
                homepages += self._search_profiles(pi.name, pi.institution.name, org_domains, with_email=True)

        # 6. fetch up to two homepages: emails plus text for the profiler
        for url in list(dict.fromkeys(homepages))[:2]:
            page_text, emails = self._fetch_page(url)
            if not page_text:
                continue
            mentions_pi = bool(parts.last) and parts.last in norm_name(page_text[:20000]).replace(" ", "")
            if mentions_pi:
                if not contact.homepage_url:
                    contact.homepage_url, contact.homepage_text = url, page_text[:6000]
                consider(emails, "homepage", url, bonus=1)
            if strong():
                break

        if best:
            contact.score, contact.email, contact.source, contact.evidence_url = best
        return contact

    # ---- helpers ------------------------------------------------------------------------------
    def _orcid(self, orcid: str) -> tuple[list[str], list[str]]:
        try:
            data = self.http.get_json(f"https://pub.orcid.org/v3.0/{orcid}/person",
                                      headers={"Accept": "application/json"}, retries=1)
        except (HttpError, NetworkError, ValueError):
            return [], []
        emails = [e.get("email", "") for e in ((data.get("emails") or {}).get("email") or []) if e.get("email")]
        urls = [((u.get("url") or {}).get("value") or "") for u in ((data.get("researcher-urls") or {}).get("researcher-url") or [])]
        return [e.lower() for e in emails if cx.valid_email(e.lower())], [u for u in urls if u.startswith("http")]

    def _epmc_emails(self, pmcid: str) -> list[str]:
        try:
            xml = self.http.get_text(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML",
                                     retries=1, max_bytes=15_000_000)
        except (HttpError, NetworkError, TooLarge):
            return []
        tags = re.findall(r"<email[^>]*>([^<]{3,120})</email>", xml)
        tags += re.findall(r'xlink:href="mailto:([^"]+)"', xml)
        return cx.extract_emails(" ".join(tags))

    @staticmethod
    def _pdf_order(urls: list[str]) -> list[str]:
        return sorted(dict.fromkeys(urls), key=lambda u: 0 if "arxiv.org" in u else (1 if "europepmc" in u or "ncbi" in u else 2))

    def _pdf_text(self, url: str) -> str:
        try:
            resp = self.http.request("GET", url, timeout=45, retries=1, max_bytes=25_000_000,
                                     headers={"Accept": "application/pdf,*/*"})
        except (HttpError, NetworkError, TooLarge) as err:
            log.debug("PDF fetch failed %s: %s", url, err)
            return ""
        return cx.pdf_first_pages_text(resp.body)

    def _search_profiles(self, name: str, institution: str, org_domains: set[str], with_email: bool = False) -> list[str]:
        query = f'"{name}" {institution}' + (" email" if with_email else "")
        results = self.web.search(query, n=8)
        parts = cx.name_parts(name)
        scored = []
        for url, title, _snippet in results:
            low = url.lower()
            if any(d in low for d in SKIP_DOMAINS) or low.endswith(".pdf"):
                continue
            score = 0
            if parts.last and parts.last in re.sub(r"[^a-z]", "", (low + title.lower())):
                score += 3
            if org_domains and cx.same_org(cx.domain_of_url(url), org_domains):
                score += 2
            if any(h in low for h in PROFILE_HINTS):
                score += 1
            if score >= 3:
                scored.append((score, url))
        return [u for _, u in sorted(scored, reverse=True)[:3]]

    def _fetch_page(self, url: str) -> tuple[str, list[str]]:
        try:
            resp = self.http.request("GET", url, timeout=25, retries=1, max_bytes=5_000_000,
                                     headers={"Accept": "text/html,application/xhtml+xml"})
        except (HttpError, NetworkError, TooLarge) as err:
            log.debug("page fetch failed %s: %s", url, err)
            return "", []
        if "html" not in resp.headers.get("content-type", "html"):
            return "", []
        raw = resp.text()
        text, links, _title = html_to_text(raw)
        emails = cx.emails_from_links(links) + cx.extract_emails(raw[:400_000])
        return text, list(dict.fromkeys(emails))
