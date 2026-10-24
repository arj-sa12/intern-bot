"""OpenAlex: paper search plus the authorship, institution and author metrics every other source lacks.

Cost model measured in Oct 2026: a search page costs 10 credits, a filtered list 1 credit, a single
record by id 0. Without OPENALEX_API_KEY the budget is about 1,000 credits a day per IP address
(shared across the IITD network); a free key raises it tenfold.
"""

from __future__ import annotations

import logging
import re
import threading

from ..models import Author, Institution, Paper
from ..net import Http, HttpError
from ..textutil import abstract_from_inverted, norm_space

log = logging.getLogger("coldmail.openalex")

WORK_FIELDS = ("id,doi,ids,title,publication_date,type,authorships,abstract_inverted_index,"
               "primary_location,best_oa_location,locations")
AUTHOR_FIELDS = "id,display_name,orcid,works_count,cited_by_count,summary_stats,last_known_institutions,counts_by_year"


class OpenAlexQuotaError(Exception):
    pass


def short_id(value: str | None) -> str | None:
    if not value:
        return None
    return value.rstrip("/").rsplit("/", 1)[-1]


def clean_doi(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().lower()
    value = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", value)
    return value or None


def parse_pmcid(value: str | None) -> str | None:
    match = re.search(r"(?:PMC)?(\d{5,9})\s*/?$", value or "", flags=re.IGNORECASE)
    return f"PMC{match.group(1)}" if match else None


def short_orcid(value: str | None) -> str | None:
    if not value:
        return None
    match = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", value)
    return match.group(0) if match else None


class OpenAlex:
    name = "openalex"
    BASE = "https://api.openalex.org"

    def __init__(self, http: Http, api_key: str = "", mailto: str = ""):
        self.http = http
        self.api_key = api_key
        self.mailto = mailto
        self.credits_remaining: int | None = None
        self._institutions: dict[str, dict] = {}
        self._lock = threading.Lock()

    def _get(self, path: str, params: dict | None = None) -> dict:
        query = dict(params or {})
        if self.api_key:
            query["api_key"] = self.api_key
        elif self.mailto:
            query["mailto"] = self.mailto
        try:
            resp = self.http.request("GET", self.BASE + path, params=query, retries=3)
        except HttpError as err:
            if err.status == 429:
                raise OpenAlexQuotaError(
                    "OpenAlex daily budget used up. Add a free OPENALEX_API_KEY in .env or try again tomorrow."
                ) from None
            raise
        remaining = resp.headers.get("x-ratelimit-remaining")
        if remaining and remaining.lstrip("-").isdigit():
            self.credits_remaining = int(remaining)
        return resp.json()

    # ---- search ------------------------------------------------------------------------------
    def search(self, query: str, from_date: str, limit: int, page: int = 1) -> list[Paper]:
        data = self._get("/works", {
            "search": query,
            "filter": f"from_publication_date:{from_date},has_abstract:true,type:article|preprint,is_retracted:false",
            "per-page": limit,
            "page": page,
            "select": WORK_FIELDS,
        })
        papers = []
        for rank, work in enumerate(data.get("results") or []):
            paper = self.to_paper(work)
            if paper:
                paper.source_rank = rank
                papers.append(paper)
        return papers

    def works_by_dois(self, dois: list[str]) -> dict[str, Paper]:
        found: dict[str, Paper] = {}
        unique = [d for d in dict.fromkeys(clean_doi(d) for d in dois) if d and "|" not in d and "," not in d]
        for i in range(0, len(unique), 50):
            chunk = unique[i:i + 50]
            try:
                data = self._get("/works", {"filter": "doi:" + "|".join(chunk), "per-page": 50, "select": WORK_FIELDS})
            except HttpError as err:
                log.debug("OpenAlex DOI lookup failed: %s", err)
                continue
            for work in data.get("results") or []:
                paper = self.to_paper(work)
                if paper and paper.doi:
                    found[paper.doi] = paper
        return found

    def authors(self, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        unique = [i for i in dict.fromkeys(ids) if i]
        for i in range(0, len(unique), 50):
            chunk = unique[i:i + 50]
            try:
                data = self._get("/authors", {"filter": "openalex:" + "|".join(chunk), "per-page": 50, "select": AUTHOR_FIELDS})
            except HttpError as err:
                log.debug("OpenAlex author lookup failed: %s", err)
                continue
            for author in data.get("results") or []:
                out[short_id(author.get("id"))] = author
        return out

    def recent_works(self, author_id: str, n: int = 6) -> list[dict]:
        try:
            data = self._get("/works", {
                "filter": f"author.id:{author_id}",
                "sort": "publication_date:desc",
                "per-page": n,
                "select": "title,publication_date,doi",
            })
        except HttpError as err:
            log.debug("OpenAlex recent works failed: %s", err)
            return []
        return [{"title": norm_space(w.get("title") or ""), "date": w.get("publication_date") or ""}
                for w in data.get("results") or [] if w.get("title")]

    def corresponding_sources(self, author_id: str, n: int = 4) -> tuple[list[str], list[str]]:
        """(PDF urls, PMC ids) of open-access papers where this author is the corresponding
        author; their email is usually printed on the first page or in the full text."""
        try:
            data = self._get("/works", {
                "filter": f"corresponding_author_ids:{author_id},is_oa:true",
                "sort": "publication_date:desc",
                "per-page": 10,
                "select": "ids,best_oa_location,locations",
            })
        except HttpError as err:
            log.debug("OpenAlex corresponding works failed: %s", err)
            return [], []
        urls: list[str] = []
        pmcids: list[str] = []
        for work in data.get("results") or []:
            pmcid = parse_pmcid((work.get("ids") or {}).get("pmcid"))
            if pmcid and pmcid not in pmcids:
                pmcids.append(pmcid)
            for loc in [work.get("best_oa_location")] + list(work.get("locations") or []):
                url = (loc or {}).get("pdf_url")
                if url and url not in urls:
                    urls.append(url)
                    break
        return urls[:n], pmcids[:n]

    def institution(self, inst_id: str | None) -> dict:
        if not inst_id:
            return {}
        with self._lock:
            if inst_id in self._institutions:
                return self._institutions[inst_id]
        try:
            data = self._get(f"/institutions/{inst_id}", {"select": "id,display_name,homepage_url,country_code,type,geo"})
        except HttpError:
            data = {}
        with self._lock:
            self._institutions[inst_id] = data
        return data

    # ---- mapping -------------------------------------------------------------------------------
    def to_paper(self, work: dict) -> Paper | None:
        title = norm_space(work.get("title") or "")
        if not title:
            return None
        authors = []
        for a in work.get("authorships") or []:
            au = a.get("author") or {}
            institutions = [
                Institution(name=i.get("display_name") or "", country_code=(i.get("country_code") or None),
                            type=i.get("type"), id=short_id(i.get("id")),
                            lineage=tuple(x for x in (short_id(v) for v in i.get("lineage") or []) if x))
                for i in a.get("institutions") or []
            ]
            authors.append(Author(
                name=norm_space(au.get("display_name") or a.get("raw_author_name") or ""),
                position=a.get("author_position") or "",
                openalex_id=short_id(au.get("id")),
                orcid=short_orcid(au.get("orcid")),
                institutions=institutions,
                countries=[c for c in a.get("countries") or [] if c],
                is_corresponding=bool(a.get("is_corresponding")),
                raw_affiliations=[s for s in a.get("raw_affiliation_strings") or [] if s],
            ))
        pdfs: list[str] = []
        arxiv_id = None
        for loc in [work.get("best_oa_location"), work.get("primary_location")] + list(work.get("locations") or []):
            if not loc:
                continue
            if loc.get("pdf_url") and loc["pdf_url"] not in pdfs:
                pdfs.append(loc["pdf_url"])
            match = re.search(r"arxiv\.org/abs/([\w.\-/]+?)(?:v\d+)?$", loc.get("landing_page_url") or "")
            if match and not arxiv_id:
                arxiv_id = match.group(1)
        primary = work.get("primary_location") or {}
        source = primary.get("source") or {}
        doi = clean_doi(work.get("doi"))
        return Paper(
            title=title,
            abstract=abstract_from_inverted(work.get("abstract_inverted_index")),
            publication_date=work.get("publication_date") or "",
            authors=authors,
            source="openalex",
            doi=doi,
            url=primary.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else None),
            venue=source.get("display_name"),
            openalex_id=short_id(work.get("id")),
            arxiv_id=arxiv_id,
            pmcid=parse_pmcid((work.get("ids") or {}).get("pmcid")),
            pdf_urls=pdfs,
            sources={"openalex"},
        )
