"""Research APIs. Each source has `name` and `search(query, from_date, limit, page) -> list[Paper]`."""

from __future__ import annotations

import logging

from .arxiv import Arxiv
from .crossref import Crossref
from .europepmc import EuropePMC
from .openalex import OpenAlex, OpenAlexQuotaError
from .semanticscholar import SemanticScholar

log = logging.getLogger("coldmail.sources")

__all__ = ["Arxiv", "Crossref", "EuropePMC", "OpenAlex", "OpenAlexQuotaError", "SemanticScholar", "build_sources"]


def build_sources(cfg, http, openalex: OpenAlex) -> list:
    built = []
    for name in cfg.research_sources:
        if name == "openalex":
            built.append(openalex)
        elif name == "arxiv":
            built.append(Arxiv(http))
        elif name == "europepmc":
            built.append(EuropePMC(http))
        elif name == "crossref":
            built.append(Crossref(http, cfg.api_contact_email))
        elif name == "semanticscholar":
            if not cfg.semantic_scholar_api_key:
                log.warning("semanticscholar skipped: without SEMANTIC_SCHOLAR_API_KEY it is rate limited almost always")
                continue
            built.append(SemanticScholar(http, cfg.semantic_scholar_api_key))
    return built
