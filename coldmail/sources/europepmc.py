"""Europe PMC: biomedical and medical-imaging literature, often with author emails in affiliations."""

from __future__ import annotations

import threading

from ..models import Author, Paper
from ..net import Http
from ..textutil import norm_space, strip_tags


class EuropePMC:
    name = "europepmc"
    URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

    def __init__(self, http: Http):
        self.http = http
        self._cursors: dict[tuple[str, int], str] = {}
        self._lock = threading.Lock()

    def search(self, query: str, from_date: str, limit: int, page: int = 1) -> list[Paper]:
        with self._lock:
            cursor = "*" if page == 1 else self._cursors.get((query, page))
        if not cursor:
            return []
        data = self.http.get_json(self.URL, params={
            "query": f"({query}) AND FIRST_PDATE:[{from_date} TO 3000-12-31]",
            "format": "json",
            "resultType": "core",
            "pageSize": limit,
            "cursorMark": cursor,
        })
        nxt = data.get("nextCursorMark")
        if nxt and nxt != cursor:
            with self._lock:
                self._cursors[(query, page + 1)] = nxt
        papers = []
        for rank, r in enumerate((data.get("resultList") or {}).get("result") or []):
            title = norm_space(strip_tags(r.get("title") or "")).rstrip(".")
            abstract = strip_tags(r.get("abstractText") or "")
            if not title or not abstract:
                continue
            authors = []
            raw_authors = ((r.get("authorList") or {}).get("author")) or []
            for i, a in enumerate(raw_authors):
                name = norm_space(f"{a.get('firstName', '')} {a.get('lastName', '')}") or a.get("fullName", "")
                affs = [x.get("affiliation", "") for x in ((a.get("authorAffiliationDetailsList") or {}).get("authorAffiliation") or [])]
                orcid = None
                author_id = a.get("authorId") or {}
                if author_id.get("type") == "ORCID":
                    orcid = author_id.get("value")
                authors.append(Author(
                    name=name,
                    position="first" if i == 0 else ("last" if i == len(raw_authors) - 1 else "middle"),
                    orcid=orcid,
                    raw_affiliations=[norm_space(x) for x in affs if x],
                ))
            pdfs = []
            for link in ((r.get("fullTextUrlList") or {}).get("fullTextUrl")) or []:
                if link.get("documentStyle") == "pdf" and link.get("availabilityCode") in ("OA", "F") and link.get("url"):
                    pdfs.append(link["url"])
            journal = ((r.get("journalInfo") or {}).get("journal") or {}).get("title")
            doi = (r.get("doi") or "").lower() or None
            papers.append(Paper(
                title=title,
                abstract=abstract,
                publication_date=r.get("firstPublicationDate") or "",
                authors=authors,
                source="europepmc",
                doi=doi,
                url=f"https://doi.org/{doi}" if doi else f"https://europepmc.org/article/{r.get('source', 'MED')}/{r.get('id', '')}",
                venue=journal or r.get("source"),
                pmcid=r.get("pmcid") or None,
                pdf_urls=pdfs,
                sources={"europepmc"},
                source_rank=rank,
            ))
        return papers
