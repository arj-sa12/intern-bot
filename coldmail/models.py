"""Data shared between agents."""

from __future__ import annotations

from dataclasses import dataclass, field

from .textutil import norm_title


@dataclass
class Institution:
    name: str
    country_code: str | None = None
    type: str | None = None
    id: str | None = None
    lineage: tuple[str, ...] = ()  # OpenAlex ids of the institution and every parent (an MPI -> the Max Planck Society)


@dataclass
class Author:
    name: str
    position: str = ""
    openalex_id: str | None = None
    orcid: str | None = None
    s2_id: str | None = None
    institutions: list[Institution] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    is_corresponding: bool = False
    raw_affiliations: list[str] = field(default_factory=list)


@dataclass
class Paper:
    title: str
    abstract: str
    publication_date: str
    authors: list[Author]
    source: str
    doi: str | None = None
    url: str | None = None
    venue: str | None = None
    openalex_id: str | None = None
    arxiv_id: str | None = None
    pmcid: str | None = None
    pdf_urls: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)
    topic_tag: str = ""
    topic_query: str = ""
    source_rank: int = 0

    def key(self) -> str:
        if self.doi:
            return "doi:" + self.doi.lower()
        if self.openalex_id:
            return "oa:" + self.openalex_id
        return "title:" + norm_title(self.title)

    def link(self) -> str:
        if self.doi and not self.doi.startswith("10.48550/"):
            return "https://doi.org/" + self.doi
        if self.arxiv_id:
            return "https://arxiv.org/abs/" + self.arxiv_id
        return self.url or (("https://doi.org/" + self.doi) if self.doi else "")


@dataclass
class PI:
    """The research group leader we would write to (usually the last or corresponding author)."""
    name: str
    openalex_id: str | None
    orcid: str | None
    institution: Institution
    country_code: str
    h_index: int | None = None
    works_count: int | None = None
    cited_by_count: int | None = None
    recent_works: int = 0
    raw_affiliations: list[str] = field(default_factory=list)
    s2_id: str | None = None


@dataclass
class Contact:
    email: str | None = None
    source: str = ""
    evidence_url: str = ""
    score: int = 0
    homepage_url: str = ""
    homepage_text: str = ""
    tried: list[str] = field(default_factory=list)


@dataclass
class Candidate:
    paper: Paper
    pi: PI
    prerank: float = 0.0
    screen: dict = field(default_factory=dict)
    contact: Contact | None = None
    profile: dict = field(default_factory=dict)
    subject: str = ""
    greeting: str = ""
    body: str = ""
    lint_notes: list[str] = field(default_factory=list)
    cv_version: str = ""
    delivery: str = ""  # "sent", "draft" or "queued" (waiting for the scheduler) once saved
    status: str = "new"
    note: str = ""
