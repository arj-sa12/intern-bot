"""arXiv API: the freshest preprints in CS, physics and EE (no key; one request every 3 seconds)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta

from ..models import Author, Paper
from ..net import Http
from ..textutil import STOPWORDS, norm_space

NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


class Arxiv:
    name = "arxiv"
    URL = "https://export.arxiv.org/api/query"

    def __init__(self, http: Http):
        self.http = http

    def search(self, query: str, from_date: str, limit: int, page: int = 1) -> list[Paper]:
        terms = [t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]*", query) if t.lower() not in STOPWORDS]
        if not terms:
            return []
        start = from_date.replace("-", "") + "0000"
        end = (date.today() + timedelta(days=1)).strftime("%Y%m%d") + "2359"
        search_query = "(" + " AND ".join(f"all:{t}" for t in terms) + f") AND submittedDate:[{start} TO {end}]"
        xml_text = self.http.get_text(self.URL, params={
            "search_query": search_query,
            "sortBy": "relevance",
            "sortOrder": "descending",
            "start": (page - 1) * limit,
            "max_results": limit,
        }, timeout=40)
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return []
        papers = []
        for rank, entry in enumerate(root.findall("a:entry", NS)):
            id_url = entry.findtext("a:id", "", NS)
            match = re.search(r"arxiv\.org/abs/(.+)$", id_url)
            if not match:
                continue
            versioned = match.group(1)
            base_id = re.sub(r"v\d+$", "", versioned)
            title = norm_space(entry.findtext("a:title", "", NS))
            if not title or title.lower() == "error":
                continue
            authors = []
            for a in entry.findall("a:author", NS):
                affs = [norm_space(x.text) for x in a.findall("arxiv:affiliation", NS) if x.text]
                authors.append(Author(name=norm_space(a.findtext("a:name", "", NS)), raw_affiliations=affs))
            for i, author in enumerate(authors):
                author.position = "first" if i == 0 else ("last" if i == len(authors) - 1 else "middle")
            doi = (entry.findtext("arxiv:doi", "", NS) or "").strip().lower() or f"10.48550/arxiv.{base_id}".lower()
            papers.append(Paper(
                title=title,
                abstract=norm_space(entry.findtext("a:summary", "", NS)),
                publication_date=(entry.findtext("a:published", "", NS) or "")[:10],
                authors=authors,
                source="arxiv",
                doi=doi,
                url=f"https://arxiv.org/abs/{base_id}",
                venue=norm_space(entry.findtext("arxiv:journal_ref", "", NS)) or "arXiv",
                arxiv_id=base_id,
                pdf_urls=[f"https://arxiv.org/pdf/{versioned}"],
                sources={"arxiv"},
                source_rank=rank,
            ))
        return papers
