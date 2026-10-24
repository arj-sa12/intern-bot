"""Scout: recent papers on your topics -> one candidate per PI, filtered and ranked (no LLM)."""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from .. import geo
from ..models import PI, Author, Candidate, Institution, Paper
from ..net import HttpError, NetworkError
from ..sources import OpenAlex, OpenAlexQuotaError
from ..store import Store
from ..textutil import clean_person_name, keyword_overlap, norm_title

log = logging.getLogger("coldmail.scout")

SKIP_TITLE = re.compile(
    r"^(a |an )?(systematic |scoping |narrative |comprehensive |brief )?(review|survey|overview)\b|"
    r"\b(erratum|corrigendum|correction to|retraction|retracted|editorial|comment on|reply to|"
    r"response to|letter to the editor|book review|conference report|proceedings of)\b",
    re.IGNORECASE,
)


def _months_ago(months: int) -> str:
    today = date.today()
    y, m = today.year, today.month - months
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, min(today.day, 28)).isoformat()


def merge(into: Paper, other: Paper) -> None:
    into.sources |= other.sources
    for url in other.pdf_urls:
        if url not in into.pdf_urls:
            into.pdf_urls.append(url)
    if len(other.abstract) > len(into.abstract) + 100:
        into.abstract = other.abstract
    into.arxiv_id = into.arxiv_id or other.arxiv_id
    into.pmcid = into.pmcid or other.pmcid
    into.venue = into.venue or other.venue
    into.source_rank = min(into.source_rank, other.source_rank)


def pick_pi_author(paper: Paper) -> Author | None:
    authors = [a for a in paper.authors if a.name]
    if not authors:
        return None
    last = authors[-1]
    if last.is_corresponding or len(authors) <= 2:
        return last
    corresponding = [a for a in authors[1:] if a.is_corresponding]
    return corresponding[-1] if corresponding else last


class Scout:
    def __init__(self, cfg, store: Store, openalex: OpenAlex, sources: list, topics: list[tuple[str, str]]):
        self.cfg = cfg
        self.store = store
        self.oa = openalex
        self.sources = sources
        self.topics = topics
        self.from_date = _months_ago(cfg.paper_max_age_months)
        self.pages: dict[tuple[str, str], int] = {}
        self.exhausted: set[tuple[str, str]] = set()
        self.seen_keys: set[str] = set()
        self.seen_pis: set[str] = set()
        self.backlog: list[Candidate] = []
        self._lock = threading.Lock()
        self.stats = {"papers": 0, "skipped_title": 0, "too_old": 0, "no_pi": 0, "already_drafted": 0,
                      "rejected_before": 0, "location": 0, "institution_type": 0, "institution_excluded": 0,
                      "seniority": 0, "inactive": 0, "blocked": 0, "too_many_authors": 0}
        self._active_topics = self._pick_topics()

    def _pick_topics(self) -> list[tuple[str, str]]:
        n = min(self.cfg.topics_per_run, len(self.topics))
        offset = int(self.store.get_state("topic_offset", 0) or 0) % max(1, len(self.topics))
        chosen = [self.topics[(offset + i) % len(self.topics)] for i in range(n)]
        self.store.set_state("topic_offset", (offset + n) % max(1, len(self.topics)))
        return chosen

    @property
    def active_topics(self) -> list[tuple[str, str]]:
        return self._active_topics

    def discover(self, target: int) -> list[Candidate]:
        """Return up to `target` new candidates, going deeper into result pages if needed.
        Extra candidates are kept for the next call instead of being thrown away."""
        tasks = [(tag, query, src) for tag, query in self._active_topics for src in self.sources]
        while len(self.backlog) < target:
            todo = [t for t in tasks if (t[1], t[2].name) not in self.exhausted
                    and self.pages.get((t[1], t[2].name), 1) <= self.cfg.max_pages_per_query]
            if not todo:
                break
            new = self._process(self._fetch(todo))
            self.backlog.extend(new)
            log.info("[scout] %d new candidate(s) from this round of searches (%d waiting)", len(new), len(self.backlog))
        ranked = self._rank(self.backlog)
        chosen, self.backlog = ranked[:target], ranked[target:]
        return chosen

    def _fetch(self, tasks) -> list[Paper]:
        def run(task):
            tag, query, src = task
            key = (query, src.name)
            with self._lock:
                page = self.pages.get(key, 1)
            try:
                papers = src.search(query, self.from_date, self.cfg.results_per_query, page)
            except OpenAlexQuotaError:
                raise
            except (HttpError, NetworkError, ValueError) as err:
                log.warning("[scout] %s search failed for '%s': %s", src.name, query, err)
                papers = []
            with self._lock:
                self.pages[key] = page + 1
                if len(papers) < self.cfg.results_per_query // 2:
                    self.exhausted.add(key)
            for p in papers:
                p.topic_tag, p.topic_query = tag, query
            return papers

        results: list[Paper] = []
        with ThreadPoolExecutor(max_workers=self.cfg.parallel_workers) as pool:
            for papers in pool.map(run, tasks):
                results.extend(papers)
        return results

    def _process(self, papers: list[Paper]) -> list[Candidate]:
        merged: dict[str, Paper] = {}
        for p in papers:
            self.stats["papers"] += 1
            keys = {p.key(), "title:" + norm_title(p.title)}
            if keys & self.seen_keys:
                continue
            existing = next((merged[k] for k in keys if k in merged), None)
            if existing:
                merge(existing, p)
                continue
            for k in keys:
                merged[k] = p
        unique = list({id(p): p for p in merged.values()}.values())
        for p in unique:
            self.seen_keys |= {p.key(), "title:" + norm_title(p.title)}

        unique = [p for p in unique if self._basic_ok(p)]
        self._enrich(unique)

        staged: list[tuple[Paper, Author]] = []
        for p in unique:
            if len(p.authors) > self.cfg.max_authors_per_paper:
                self.stats["too_many_authors"] += 1
                continue
            author = pick_pi_author(p)
            if not author or not author.openalex_id:
                self.stats["no_pi"] += 1
                continue
            staged.append((p, author))

        metrics = self.oa.authors([a.openalex_id for _, a in staged])
        candidates = []
        for paper, author in staged:
            cand = self._make_candidate(paper, author, metrics.get(author.openalex_id))
            if cand:
                candidates.append(cand)
        return candidates

    def _basic_ok(self, p: Paper) -> bool:
        if SKIP_TITLE.search(p.title) or len(p.abstract) < 400:
            self.stats["skipped_title"] += 1
            return False
        if not p.publication_date or p.publication_date < self.from_date:
            self.stats["too_old"] += 1
            return False
        if self.store.paper_drafted(p):
            self.stats["already_drafted"] += 1
            return False
        if self.store.paper_recently_rejected(p, self.cfg.seen_ttl_days):
            self.stats["rejected_before"] += 1
            return False
        return True

    def _enrich(self, papers: list[Paper]) -> None:
        """Fill authorships/institutions from OpenAlex for papers found through other sources."""
        need = [p for p in papers if "openalex" not in p.sources and p.doi]
        if not need:
            return
        found = self.oa.works_by_dois([p.doi for p in need])
        for p in need:
            oa_paper = found.get(p.doi)
            if not oa_paper or not oa_paper.authors:
                continue
            by_name = {norm_title(a.name): a for a in p.authors}
            for a in oa_paper.authors:
                original = by_name.get(norm_title(a.name))
                if original:
                    a.raw_affiliations = list(dict.fromkeys(a.raw_affiliations + original.raw_affiliations))
                    a.orcid = a.orcid or original.orcid
                    a.s2_id = a.s2_id or original.s2_id
            p.authors = oa_paper.authors
            p.openalex_id = oa_paper.openalex_id
            p.pmcid = p.pmcid or oa_paper.pmcid
            p.sources.add("openalex")
            for url in oa_paper.pdf_urls:
                if url not in p.pdf_urls:
                    p.pdf_urls.append(url)

    def _make_candidate(self, paper: Paper, author: Author, metrics: dict | None) -> Candidate | None:
        cfg = self.cfg
        if not metrics:
            self.stats["no_pi"] += 1
            return None
        institution = self._institution_for(author, metrics)
        if not institution:
            self.stats["location"] += 1
            return None
        if excluded(institution, cfg):
            self.stats["institution_excluded"] += 1  # left to another bot (../purdue_surf, ../target_institutes, ../tiip)
            return None
        pi = PI(
            name=clean_person_name(metrics.get("display_name") or author.name),
            openalex_id=author.openalex_id,
            orcid=author.orcid or _orcid(metrics.get("orcid")),
            institution=institution,
            country_code=institution.country_code or "",
            h_index=(metrics.get("summary_stats") or {}).get("h_index"),
            works_count=metrics.get("works_count"),
            cited_by_count=metrics.get("cited_by_count"),
            recent_works=_recent_works(metrics),
            raw_affiliations=author.raw_affiliations,
            s2_id=author.s2_id,
        )
        if pi.openalex_id in self.seen_pis:
            return None
        if self.store.pi_drafted(pi):
            self.stats["already_drafted"] += 1
            return None
        if self.store.pi_blocked(pi, cfg.no_email_retry_days):
            self.stats["blocked"] += 1
            return None
        if institution.type and cfg.institution_types and institution.type not in cfg.institution_types:
            self.stats["institution_type"] += 1
            return None
        h = pi.h_index or 0
        if h < cfg.pi_min_h_index or h > cfg.pi_max_h_index or (pi.works_count or 0) < cfg.pi_min_works:
            self.stats["seniority"] += 1
            return None
        if pi.recent_works < 2:
            self.stats["inactive"] += 1
            return None
        self.seen_pis.add(pi.openalex_id)
        weight = cfg.location_weights.weight(pi.country_code)
        return Candidate(paper=paper, pi=pi, prerank=self._prerank(paper) * weight)

    def _institution_for(self, author: Author, metrics: dict) -> Institution | None:
        """First affiliation on this paper that passes the location filter; falls back to the
        author's last known institution when the paper record has no affiliation."""
        options = list(author.institutions)
        if not any(i.country_code for i in options):
            for i in metrics.get("last_known_institutions") or []:
                options.append(Institution(name=i.get("display_name") or "", country_code=i.get("country_code"),
                                           type=i.get("type"), id=(i.get("id") or "").rsplit("/", 1)[-1] or None,
                                           lineage=tuple(x.rsplit("/", 1)[-1] for x in i.get("lineage") or [] if x)))
            if not options and author.raw_affiliations:
                code = geo.guess_country_code(author.raw_affiliations[0])
                options.append(Institution(name=author.raw_affiliations[0][:120], country_code=code))
        for inst in options:
            if inst.country_code and self.cfg.geo_filter.allows(inst.country_code):
                return inst
        if options and not self.cfg.geo_filter.active and options[0].name:
            return options[0]
        return None

    def _prerank(self, paper: Paper) -> float:
        try:
            age = (datetime.now().date() - date.fromisoformat(paper.publication_date[:10])).days
        except ValueError:
            age = 365
        span = max(30, self.cfg.paper_max_age_months * 30)
        recency = max(0.0, 1 - age / span)
        overlap = keyword_overlap(paper.topic_query, f"{paper.title} {paper.abstract}")
        rank_bonus = 1 / (1 + paper.source_rank / 10)
        pdf_bonus = 0.15 if paper.pdf_urls else 0.0
        return 0.45 * overlap + 0.30 * recency + 0.15 * rank_bonus + pdf_bonus

    def _rank(self, candidates: list[Candidate]) -> list[Candidate]:
        """Best first, interleaving topics so one topic cannot take every slot."""
        by_topic: dict[str, list[Candidate]] = {}
        for c in sorted(candidates, key=lambda c: c.prerank, reverse=True):
            by_topic.setdefault(c.paper.topic_query, []).append(c)
        ordered = []
        while any(by_topic.values()):
            for query in list(by_topic):
                if by_topic[query]:
                    ordered.append(by_topic[query].pop(0))
        return ordered


def excluded(inst: Institution, cfg) -> bool:
    """INSTITUTIONS_EXCLUDED: by a part of the name, or by OpenAlex id (the institution or any parent of it)."""
    if any(part in (inst.name or "").lower() for part in cfg.institutions_excluded):
        return True
    return bool({inst.id, *inst.lineage} & cfg.institution_ids_excluded)


def _orcid(value: str | None) -> str | None:
    if not value:
        return None
    match = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", value)
    return match.group(0) if match else None


def _recent_works(metrics: dict) -> int:
    this_year = date.today().year
    return sum(int(c.get("works_count") or 0) for c in metrics.get("counts_by_year") or []
               if int(c.get("year") or 0) >= this_year - 1)
