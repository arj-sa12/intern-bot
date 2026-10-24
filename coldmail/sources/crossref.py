"""Crossref: broad journal and conference coverage (abstracts only for some publishers)."""

from __future__ import annotations

import re

from ..models import Author, Institution, Paper
from ..net import Http
from ..textutil import norm_space, strip_tags


class Crossref:
    name = "crossref"
    URL = "https://api.crossref.org/works"

    def __init__(self, http: Http, mailto: str = ""):
        self.http = http
        self.mailto = mailto

    def search(self, query: str, from_date: str, limit: int, page: int = 1) -> list[Paper]:
        data = self.http.get_json(self.URL, params={
            "query": query,
            "filter": f"from-pub-date:{from_date},type:journal-article,type:posted-content,type:proceedings-article",
            "rows": limit,
            "offset": (page - 1) * limit,
            "select": "DOI,title,author,abstract,published,container-title,link,URL",
            "mailto": self.mailto or None,
        })
        papers = []
        for rank, it in enumerate((data.get("message") or {}).get("items") or []):
            title = norm_space(strip_tags((it.get("title") or [""])[0]))
            abstract = re.sub(r"^abstract\s*", "", strip_tags(it.get("abstract") or ""), flags=re.IGNORECASE)
            if not title or not abstract:
                continue
            raw_authors = it.get("author") or []
            authors = []
            for i, a in enumerate(raw_authors):
                affs = [x.get("name", "") for x in a.get("affiliation") or [] if x.get("name")]
                orcid = None
                if a.get("ORCID"):
                    match = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", a["ORCID"])
                    orcid = match.group(0) if match else None
                authors.append(Author(
                    name=norm_space(f"{a.get('given', '')} {a.get('family', '')}") or a.get("name", ""),
                    position="first" if i == 0 else ("last" if i == len(raw_authors) - 1 else "middle"),
                    orcid=orcid,
                    institutions=[Institution(name=x) for x in affs],
                    raw_affiliations=affs,
                ))
            parts = ((it.get("published") or {}).get("date-parts") or [[None]])[0]
            year = parts[0] if parts else None
            if not year:
                continue
            month = parts[1] if len(parts) > 1 else 1
            day = parts[2] if len(parts) > 2 else 1
            pdfs = [ln["URL"] for ln in it.get("link") or [] if ln.get("content-type") == "application/pdf" and ln.get("URL")]
            doi = (it.get("DOI") or "").lower() or None
            papers.append(Paper(
                title=title,
                abstract=abstract,
                publication_date=f"{year:04d}-{month:02d}-{day:02d}",
                authors=authors,
                source="crossref",
                doi=doi,
                url=it.get("URL"),
                venue=(it.get("container-title") or [None])[0],
                pdf_urls=pdfs,
                sources={"crossref"},
                source_rank=rank,
            ))
        return papers
