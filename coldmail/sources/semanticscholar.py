"""Semantic Scholar: good relevance ranking and author homepages. Needs a free key in practice;
the keyless shared pool answers 429 most of the time."""

from __future__ import annotations

from ..models import Author, Paper
from ..net import Http, HttpError, NetworkError
from ..textutil import norm_name, norm_space


class SemanticScholar:
    name = "semanticscholar"
    BASE = "https://api.semanticscholar.org/graph/v1"

    def __init__(self, http: Http, api_key: str = ""):
        self.http = http
        self.api_key = api_key

    def _headers(self) -> dict:
        return {"x-api-key": self.api_key} if self.api_key else {}

    def search(self, query: str, from_date: str, limit: int, page: int = 1) -> list[Paper]:
        data = self.http.get_json(self.BASE + "/paper/search", params={
            "query": query,
            "year": f"{from_date[:4]}-",
            "limit": limit,
            "offset": (page - 1) * limit,
            "fields": "title,abstract,publicationDate,externalIds,authors,venue,openAccessPdf,url",
        }, headers=self._headers())
        papers = []
        for rank, p in enumerate(data.get("data") or []):
            title = norm_space(p.get("title") or "")
            abstract = norm_space(p.get("abstract") or "")
            published = p.get("publicationDate") or ""
            if not title or not abstract or (published and published < from_date):
                continue
            ids = p.get("externalIds") or {}
            doi = (ids.get("DOI") or "").lower() or (f"10.48550/arxiv.{ids['ArXiv']}".lower() if ids.get("ArXiv") else None)
            raw = p.get("authors") or []
            authors = [Author(name=norm_space(a.get("name") or ""), s2_id=a.get("authorId"),
                              position="first" if i == 0 else ("last" if i == len(raw) - 1 else "middle"))
                       for i, a in enumerate(raw)]
            pdf = (p.get("openAccessPdf") or {}).get("url")
            papers.append(Paper(
                title=title, abstract=abstract, publication_date=published, authors=authors,
                source="semanticscholar", doi=doi, url=p.get("url"), venue=p.get("venue") or None,
                arxiv_id=ids.get("ArXiv"), pdf_urls=[pdf] if pdf else [], sources={"semanticscholar"},
                source_rank=rank,
            ))
        return papers

    def homepage(self, doi: str | None, name: str) -> str | None:
        if not doi:
            return None
        try:
            data = self.http.get_json(f"{self.BASE}/paper/DOI:{doi}", params={"fields": "authors.name,authors.homepage"},
                                      headers=self._headers(), retries=1)
        except (HttpError, NetworkError):
            return None
        target = norm_name(name).split()
        for a in data.get("authors") or []:
            parts = norm_name(a.get("name") or "").split()
            if a.get("homepage") and parts and target and parts[-1] == target[-1]:
                return a["homepage"]
        return None
