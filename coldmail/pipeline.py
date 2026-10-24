"""Orchestrator: runs the agents in order until N drafts are saved (or candidates run out)."""

from __future__ import annotations

import getpass
import json
import logging
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__, geo, style, timezones
from .agents.contact import ContactFinder
from .agents.editor import Editor
from .agents.mailer import Mailer, MailboxError, SendError, Sender, build_message
from .agents.profiler import Profiler
from .agents.scout import Scout
from .agents.screener import Screener
from .agents.writer import Writer, pick_style
from .config import DIFFICULTY_ORDER, Config, cv_for, load_topics
from .textutil import sentences
from .llm import LLMConfigError, make_clients
from .models import Candidate
from .net import Http
from .outbox import Outbox, file_sha256
from .report import write_report
from .sources import OpenAlex, OpenAlexQuotaError, SemanticScholar, build_sources
from .store import Store
from .websearch import WebSearch

log = logging.getLogger("coldmail")


def setup_logging(log_file: Path, level: str) -> None:
    root = logging.getLogger("coldmail")
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(getattr(logging, level, logging.INFO))
    console.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(console)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)


def user_agent(cfg: Config) -> str:
    contact = f"; mailto:{cfg.api_contact_email}" if cfg.api_contact_email else ""
    return f"coldmail-pipeline/{__version__} (academic internship outreach{contact})"


@dataclass
class RunState:
    target: int
    saved: int = 0
    issued: int = 0
    drafted: list[Candidate] = field(default_factory=list)
    finished: list[Candidate] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reserve(self) -> int:
        """Claims a draft slot; returns its 1-based number, or 0 when all slots are taken."""
        with self.lock:
            if self.saved >= self.target:
                return 0
            self.saved += 1
            self.issued += 1
            return self.issued

    def release(self) -> None:
        with self.lock:
            self.saved -= 1

    @property
    def full(self) -> bool:
        with self.lock:
            return self.saved >= self.target


class Pipeline:
    def __init__(self, cfg: Config, n_mails: int, dry_run: bool):
        self.cfg = cfg
        self.n = n_mails
        self.dry_run = dry_run
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.run_dir = cfg.output_dir / "runs" / self.run_id
        setup_logging(self.run_dir / "pipeline.log", cfg.log_level)
        self.profile = cfg.about_me_path.read_text(encoding="utf-8")
        self.store = Store(cfg.data_dir)
        self.http = Http(user_agent(cfg))
        self.oa = OpenAlex(self.http, cfg.openalex_api_key, cfg.api_contact_email)
        self.sources = build_sources(cfg, self.http, self.oa)
        self.topics = load_topics(cfg)
        self.llm, self.llm_fast = make_clients(cfg, self.http)
        s2 = SemanticScholar(self.http, cfg.semantic_scholar_api_key) if cfg.semantic_scholar_api_key else None
        web = WebSearch(self.http, cfg.web_search_provider, cfg.brave_api_key, cfg.tavily_api_key)
        self.scout = Scout(cfg, self.store, self.oa, self.sources, self.topics)
        self.screener = Screener(self.llm_fast, self.profile, cfg)
        self.finder = ContactFinder(cfg, self.http, self.oa, web, s2)
        self.profiler = Profiler(self.llm_fast, self.oa, self.profile)
        self.writer = Writer(self.llm, self.profile, cfg)
        self.editor = Editor(self.llm, self.profile, cfg)
        self.mailer: Mailer | None = None
        self.sender: Sender | None = None
        self.send_live = False  # True only when SEND_MODE=send was confirmed for this run
        self.queue_live = False  # True when SEND_MODE=schedule: finished emails go to the outbox
        self.outbox = Outbox(cfg.outbox_dir)
        self._sends_inflight = 0
        self.state = RunState(target=n_mails)
        self.screened: list[Candidate] = []
        self.used_lines: list[str] = []  # sentences of drafts saved this run, so later ones vary
        self.fatal: LLMConfigError | None = None  # set by any worker; stops the whole run

    # ---- main loop ------------------------------------------------------------------------------
    def run(self) -> int:
        cfg = self.cfg
        log.info("Run %s: %d email(s) wanted%s", self.run_id, self.n, " (dry run, nothing goes to your mailbox)" if self.dry_run else "")
        log.info("Topics this run: %s", "; ".join(q for _, q in self.scout.active_topics))
        log.info("Sources: %s | %s | papers since %s", ", ".join(s.name for s in self.sources),
                 cfg.geo_filter.describe(), self.scout.from_date)
        log.info("Location priority: %s", cfg.location_weights.describe())
        try:
            for llm in dict.fromkeys((self.llm, self.llm_fast)):
                llm.preflight()
                log.info("LLM OK: %s (%s API)", llm.label,
                         "Responses" if llm.style == "responses" else "Chat Completions")
        except LLMConfigError as err:
            log.error("Stopped before searching. %s", err)
            return 2
        want_send = cfg.send_mode == "send" and not self.dry_run
        self.queue_live = cfg.send_mode == "schedule" and not self.dry_run
        password = ""
        if not self.dry_run and (cfg.save_to_imap or want_send):
            password = cfg.imap_password or getpass.getpass(f"IITD mail password for {cfg.imap_username}: ")
        if want_send:
            self.send_live = self._start_sending(password)
        if self.queue_live:
            log.info("Schedule mode: finished emails wait in %s (one folder per country); scheduler.py sends "
                     "them at a good local time.", self.outbox.root / "queue")
        if not self.dry_run and cfg.save_to_imap:
            self.mailer = Mailer(cfg, password, need_sent=self.send_live and cfg.save_sent_copy)
            try:
                folder = self.mailer.connect()
            except MailboxError as err:
                if not self.queue_live:
                    raise
                log.warning("Mailbox not reachable (%s). Queued emails do not need it; the scheduler sends them "
                            "once you are on the IITD network.", err)
                self.mailer = None
            else:
                if self.send_live:
                    log.info("Mailbox OK: sent copies go to '%s', any fallback drafts to '%s'",
                             self.mailer.sent_folder or "(no Sent folder found)", folder)
                elif self.queue_live:
                    log.info("Mailbox OK: only emails that cannot be queued become drafts in '%s'", folder)
                else:
                    log.info("Mailbox OK: drafts will go to '%s'", folder)
        try:
            for _round in range(3):
                need = self.n - self.state.saved
                if need <= 0:
                    break
                candidates = self.scout.discover(need * cfg.screen_multiplier)
                if not candidates:
                    log.info("[scout] no more new candidates")
                    break
                fits = self._screen(candidates)
                if self.fatal:
                    raise self.fatal
                self._draft(fits)
                if self.fatal:
                    raise self.fatal
        except OpenAlexQuotaError as err:
            log.error("Stopped: %s", err)
        except LLMConfigError as err:
            log.error("Stopped: %s", err)
        except KeyboardInterrupt:
            log.error("Interrupted; drafts saved so far are kept.")
        finally:
            self.store.save()
            if self.mailer:
                self.mailer.close()
        report_path = write_report(self)
        self._summary(report_path)
        return 0 if self.state.saved else 1

    # ---- send mode -----------------------------------------------------------------------------------
    def _start_sending(self, password: str) -> bool:
        """Decides whether this run really sends: daily limit, explicit confirmation, SMTP login."""
        cfg = self.cfg
        left = self._sends_left_today()
        if left <= 0:
            log.warning("SEND_MODE=send, but today's limit of %d sends is used up: this run saves drafts instead.",
                        cfg.max_sends_per_day)
            return False
        planned = min(self.n, left)
        if cfg.send_confirm:
            if not sys.stdin.isatty():
                log.warning("SEND_MODE=send needs a typed confirmation (or SEND_CONFIRM=false): saving drafts instead.")
                return False
            answer = input(f"SEND MODE: up to {planned} email(s) will be sent from {cfg.sender_email} without your review. "
                           "Type SEND to continue (anything else saves drafts): ").strip()
            if answer != "SEND":
                log.info("Not confirmed: this run saves drafts instead.")
                return False
        self.sender = Sender(cfg, cfg.smtp_password or password)
        try:
            self.sender.check()
        except SendError as err:
            log.error("SMTP check failed (%s): this run saves drafts instead.", err)
            self.sender = None
            return False
        log.info("Send mode ON: up to %d email(s) will be sent, about %ds apart (limit %d a day).",
                 planned, cfg.send_delay_seconds, cfg.max_sends_per_day)
        if self.n > left:
            log.info("Only %d send(s) left today; the other emails will be saved as drafts.", left)
        return True

    def _sends_today(self) -> int:
        """This pipeline's own sends today plus the scheduler's; both share MAX_SENDS_PER_DAY."""
        counts = self.store.get_state("sent_per_day", {}) or {}
        return int(counts.get(date.today().isoformat(), 0)) + self.outbox.sent_on(date.today(), timezones.local_zone())

    def _sends_left_today(self) -> int:
        return max(0, self.cfg.max_sends_per_day - self._sends_today())

    def _reserve_send(self) -> bool:
        with self.state.lock:
            if self._sends_today() + self._sends_inflight >= self.cfg.max_sends_per_day:
                return False
            self._sends_inflight += 1
            return True

    def _finish_send(self, sent: bool) -> None:
        with self.state.lock:
            self._sends_inflight -= 1
            if sent:
                today = date.today()
                counts = dict(self.store.get_state("sent_per_day", {}) or {})
                counts[today.isoformat()] = int(counts.get(today.isoformat(), 0)) + 1
                cutoff = (today - timedelta(days=14)).isoformat()
                self.store.set_state("sent_per_day", {k: v for k, v in counts.items() if k >= cutoff})
                self.store.save()

    def _screen(self, candidates: list[Candidate]) -> list[Candidate]:
        log.info("[screener] judging %d paper(s) for fit and difficulty", len(candidates))

        def screen_one(cand: Candidate) -> Candidate:
            if self.fatal:
                cand.status, cand.note = "skipped", "run stopped"
                return cand
            try:
                return self.screener.screen(cand)
            except LLMConfigError as err:
                self.fatal = err
                cand.status, cand.note = "error", str(err)
                return cand

        with ThreadPoolExecutor(max_workers=self.cfg.parallel_workers) as pool:
            results = list(pool.map(screen_one, candidates))
        self.screened.extend(results)
        for c in results:
            if c.status == "rejected":
                self.store.reject_paper(c.paper, c.note)
        fits = [c for c in results if c.status == "fit"]
        weights = self.cfg.location_weights
        fits.sort(key=lambda c: (-c.screen["fit_score"] * weights.weight(c.pi.country_code),
                                 DIFFICULTY_ORDER[c.screen["difficulty"]], -c.prerank))
        log.info("[screener] %d good fit(s) out of %d", len(fits), len(results))
        return fits

    def _draft(self, fits: list[Candidate]) -> None:
        i = 0
        while i < len(fits) and not self.state.full and not self.fatal:
            need = self.n - self.state.saved
            batch = fits[i:i + max(1, min(self.cfg.parallel_workers, need + 1))]
            i += len(batch)
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                list(pool.map(self._process, batch))

    # ---- one candidate through contact -> profile -> write -> edit -> save ----------------------
    def _process(self, cand: Candidate) -> None:
        cfg, pi = self.cfg, cand.pi
        try:
            if self.state.full or self.fatal:
                cand.status, cand.note = "skipped", "enough drafts already" if self.state.full else "run stopped"
                return
            cand.contact = self.finder.find(cand)
            email = cand.contact.email
            if not email:
                cand.status, cand.note = "no_email", "no matching email found (" + ", ".join(cand.contact.tried) + ")"
                self.store.block_pi(pi, "no_email")
                if cfg.require_email:
                    return
            if email and self.store.pi_drafted(pi, email):
                cand.status, cand.note = "duplicate", "already in draftbin"
                return
            cand.profile = self.profiler.run(cand)
            if cand.profile.get("do_not_contact"):
                cand.status, cand.note = "do_not_contact", "their page asks not to be emailed about positions"
                self.store.block_pi(pi, "do_not_contact")
                return
            if self.state.full:
                cand.status, cand.note = "skipped", "enough drafts already"
                return
            with self.state.lock:
                avoid = list(self.used_lines)
            draft = self.writer.write(cand, pick_style(), avoid)
            if draft.get("skip") or not draft.get("body"):
                cand.status, cand.note = "writer_skipped", str(draft.get("reason") or "no honest hook")
                self.store.reject_paper(cand.paper, cand.note)
                return
            ok, subject, body, notes = self.editor.review(cand, str(draft.get("subject") or ""), str(draft["body"]), avoid)
            cand.lint_notes = notes
            if not ok:
                cand.status, cand.note = "failed_checks", "; ".join(notes)[:300]
                return
            salutation = cand.profile.get("salutation", "Professor")
            greeting_name = style.sanitize(str(cand.profile.get("greeting_name") or pi.name.split()[-1]))
            cand.greeting = f"Dear {salutation} {greeting_name},"
            cand.subject, cand.body = subject, body
            slot = self.state.reserve()
            if not slot:
                cand.status, cand.note = "skipped", "enough drafts already"
                return
            try:
                self._save(cand, slot)
            except (MailboxError, OSError) as err:
                self.state.release()
                cand.status, cand.note = "mailbox_error", str(err)
                log.error("[mailer] could not save draft for %s: %s", pi.name, err)
                return
            cand.status = "drafted"
            with self.state.lock:
                self.state.drafted.append(cand)
                count = len(self.state.drafted)
                self.used_lines += [subject] + sentences(body)
                self.used_lines = self.used_lines[-40:]
            log.info("[%s %d/%d] %s, %s (%s): \"%s\"", cand.delivery or "draft", count, self.n,
                     pi.name, pi.institution.name, geo.country_name(pi.country_code) or "?", subject)
        except OpenAlexQuotaError:
            raise
        except LLMConfigError as err:
            self.fatal = err
            cand.status, cand.note = "error", str(err)
        except Exception as err:  # one bad candidate must not stop the run
            log.debug("candidate failed", exc_info=True)
            cand.status, cand.note = "error", f"{type(err).__name__}: {err}"
        finally:
            with self.state.lock:
                self.state.finished.append(cand)

    def full_text(self, cand: Candidate) -> str:
        return f"{cand.greeting}\n\n{cand.body}\n\n{self.cfg.sign_off}\n{self.cfg.signature}\n"

    def _save(self, cand: Candidate, index: int) -> None:
        cfg, pi = self.cfg, cand.pi
        to_email = cand.contact.email if cand.contact and cand.contact.email else ""
        cv_path, cand.cv_version = cv_for(cfg, cand.screen.get("topic_tag") or cand.paper.topic_tag)
        msg = build_message(
            sender_name=cfg.sender_name, sender_email=cfg.sender_email, to_name=pi.name, to_email=to_email,
            subject=cand.subject, body=self.full_text(cand),
            attachment=cv_path if cfg.attach_cv else None, attachment_name=cfg.cv_attachment_name,
        )
        slug = "".join(ch if ch.isalnum() else "_" for ch in pi.name)[:40]
        local = self.run_dir / "drafts" / f"{index:02d}_{slug}.eml"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(msg.as_bytes())
        delivery = "draft"
        queue_id = ""
        if self.queue_live and to_email:
            queue_id = self._enqueue(cand, msg, f"{self.run_id}-{index:02d}-{slug}", cv_path)
            delivery = "queued"
        elif self.send_live and self.sender and to_email and self._reserve_send():
            try:
                self.sender.send(msg, to_email)
                delivery = "sent"
            except SendError as err:
                log.warning("[sender] could not send to %s (%s); saving it as a draft instead", to_email, err)
                if err.fatal:
                    self.send_live = False
                    log.error("[sender] SMTP login refused: the rest of this run saves drafts.")
            finally:
                self._finish_send(delivery == "sent")
            if delivery == "sent" and self.mailer and cfg.save_sent_copy:
                try:
                    self.mailer.save_sent(msg)
                except Exception as err:  # the email is already sent; only the Sent copy failed
                    log.warning("[mailer] sent, but could not file a copy in Sent: %s", err)
        if delivery == "draft" and self.mailer:
            self.mailer.save_draft(msg)
        cand.delivery = delivery
        if not self.dry_run:
            self.store.add_draft({
                "prof_name": pi.name,
                "prof_email": to_email,
                "email_source": cand.contact.source if cand.contact else "",
                "email_evidence": cand.contact.evidence_url if cand.contact else "",
                "openalex_author_id": pi.openalex_id,
                "orcid": pi.orcid,
                "institution": pi.institution.name,
                "country": geo.country_name(pi.country_code) or pi.country_code,
                "paper_title": cand.paper.title,
                "paper_doi": cand.paper.doi,
                "paper_url": cand.paper.link(),
                "paper_date": cand.paper.publication_date,
                "fit_score": cand.screen.get("fit_score"),
                "topic": cand.screen.get("topic_tag") or cand.paper.topic_tag,
                "cv_version": cand.cv_version,
                "subject": cand.subject,
                "delivery": delivery,
                "imap_folder": "" if delivery == "queued" or not self.mailer else (
                    self.mailer.sent_folder if delivery == "sent" else self.mailer.folder),
                "outbox_id": queue_id,
                "message_id": msg["Message-ID"],
                "run_id": self.run_id,
            }, pi, cand.paper, to_email)

    def _enqueue(self, cand: Candidate, msg, item_id: str, cv_path: Path) -> str:
        """Puts a finished email in its country's outbox bucket for scheduler.py."""
        pi = cand.pi
        zone, how = self._zone_for(pi)
        fit = cand.screen.get("fit_score") or 0
        attach = self.cfg.attach_cv and cv_path.exists()
        item = self.outbox.add(msg, {
            "id": item_id,
            "to_email": cand.contact.email,
            "to_name": pi.name,
            "subject": cand.subject,
            "message_id": msg["Message-ID"],
            "country_code": pi.country_code,
            "country": geo.country_name(pi.country_code) or "",
            "institution": pi.institution.name,
            "timezone": zone,
            "timezone_source": how,
            "priority": round(float(fit) * self.cfg.location_weights.weight(pi.country_code), 3),
            "fit_score": fit,
            "cv_version": cand.cv_version,
            "cv_file": str(cv_path) if attach else "",
            "cv_sha256": file_sha256(cv_path) if attach else "",
            "run_id": self.run_id,
        })
        return item.id

    def _zone_for(self, pi) -> tuple[str, str]:
        """Time zone of the professor's institution; city and region matter only in multi-zone countries."""
        code = pi.country_code
        if timezones.is_multizone(code) and pi.institution.id:
            try:
                place = (self.oa.institution(pi.institution.id) or {}).get("geo") or {}
                return timezones.zone_for(code, city=place.get("city"), region=place.get("region"),
                                          lat=place.get("latitude"), lon=place.get("longitude"))
            except Exception as err:  # the zone is a nicety; never lose the email over it
                log.debug("institution lookup for the time zone failed: %s", err)
        return timezones.zone_for(code)

    def _summary(self, report_path: Path) -> None:
        usage = self.llm.usage if self.llm is self.llm_fast else {
            k: self.llm.usage[k] + self.llm_fast.usage[k] for k in self.llm.usage}
        counts: dict[str, int] = {}
        for c in self.screened:  # same objects the later agents updated in place
            counts[c.status] = counts.get(c.status, 0) + 1
        log.info("")
        sent = sum(1 for c in self.state.drafted if c.delivery == "sent")
        queued = [c for c in self.state.drafted if c.delivery == "queued"]
        if queued:
            drafts = self.state.saved - len(queued) - sent
            log.info("Done: %d queued for the scheduler%s, of %d wanted.", len(queued),
                     f" and {drafts} saved as draft(s)" if drafts else "", self.n)
            buckets = Counter(geo.country_name(c.pi.country_code) or "unknown" for c in queued)
            log.info("Buckets: %s", ", ".join(f"{name} {n}" for name, n in buckets.most_common()))
            log.info("They go out when scheduler.py runs (python3 scheduler.py in another terminal; "
                     "python3 scheduler.py --plan shows the times).")
        elif sent:
            log.info("Done: %d sent and %d saved as draft(s), of %d wanted.", sent, self.state.saved - sent, self.n)
        else:
            log.info("Done: %d of %d draft(s) saved%s.", self.state.saved, self.n,
                     "" if self.dry_run else (" to your Drafts folder" if self.mailer else ""))
        log.info("Outcomes: %s", ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none")
        log.info("LLM usage: %d calls, %d input + %d output tokens", usage["calls"], usage["prompt_tokens"], usage["completion_tokens"])
        if self.oa.credits_remaining is not None:
            log.info("OpenAlex credits left today: %s", self.oa.credits_remaining)
        log.info("Report: %s", report_path)
        if self.state.saved < self.n:
            log.info("Fewer drafts than asked: run again (it digs deeper and skips everyone already handled), "
                     "add topics, or relax MIN_FIT_SCORE / PI_MAX_H_INDEX / location filters.")

    def dump_candidates(self) -> list[dict]:
        rows = []
        seen = set()
        for c in self.screened + self.state.finished:
            if id(c) in seen:
                continue
            seen.add(id(c))
            rows.append({
                "status": c.status, "note": c.note, "pi": c.pi.name, "institution": c.pi.institution.name,
                "country": geo.country_name(c.pi.country_code), "h_index": c.pi.h_index,
                "paper": c.paper.title, "date": c.paper.publication_date, "link": c.paper.link(),
                "topic": c.paper.topic_query, "fit": c.screen.get("fit_score"), "difficulty": c.screen.get("difficulty"),
                "email": c.contact.email if c.contact else None,
                "email_source": c.contact.source if c.contact else None,
            })
        return rows


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
