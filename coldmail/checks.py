"""`python3 run.py --check`: verify config, Azure, mailbox and every research API before a real run."""

from __future__ import annotations

import getpass
import logging

from .agents.mailer import Mailer, MailboxError, SendError, Sender
from .config import Config, load_topics, validate
from .llm import ChatClient, LLMError, model_names
from .net import Http, HttpError, NetworkError
from .sources import Arxiv, Crossref, EuropePMC, OpenAlex
from .websearch import WebSearch


def _line(ok: bool | None, label: str, detail: str = "") -> bool:
    mark = {True: " OK ", False: "FAIL", None: "SKIP"}[ok]
    print(f"[{mark}] {label}" + (f": {detail}" if detail else ""))
    return ok is not False


def run_checks(cfg: Config) -> int:
    logging.getLogger("coldmail").setLevel(logging.ERROR)  # results are printed below instead
    all_ok = True
    problems = validate(cfg)
    all_ok &= _line(not problems, "config", "; ".join(problems) if problems else str(cfg.env_path))
    all_ok &= _line(cfg.about_me_path.exists(), "profile", str(cfg.about_me_path))
    if cfg.attach_cv:
        versions = sorted(set(cfg.cv_versions.values()) | {cfg.cv_default_version})
        found = [v for v in versions if (cfg.cv_dir / cfg.cv_file_pattern.format(version=v)).exists()]
        if cfg.cv_dir.exists():
            all_ok &= _line(len(found) == len(versions), "CV versions",
                            f"{len(found)}/{len(versions)} found in {cfg.cv_dir} ({', '.join(found)}), sent as {cfg.cv_attachment_name}")
        else:
            all_ok &= _line(cfg.cv_path.exists(), "CV attachment", f"{cfg.cv_path} (single CV, sent as {cfg.cv_attachment_name})")
    try:
        topics = load_topics(cfg)
        all_ok &= _line(bool(topics), "topics", f"{len(topics)} topics, {cfg.topics_per_run} used per run")
    except OSError as err:
        all_ok &= _line(False, "topics", str(err))
    _line(True, "location filter", cfg.geo_filter.describe())
    _line(True, "location priority", cfg.location_weights.describe())

    http = Http("coldmail-pipeline/check")
    provider = {"openai": "OpenAI", "bedrock": "Amazon Bedrock"}.get(cfg.llm_provider, "Azure OpenAI")
    has_creds = {"openai": bool(cfg.openai_api_key), "bedrock": bool(cfg.bedrock_api_key)}.get(
        cfg.llm_provider, bool(cfg.azure_endpoint and cfg.azure_api_key))
    main_name, fast_name = model_names(cfg)
    if has_creds and main_name:
        for label, name in ((provider, main_name), (f"{provider} (fast)", fast_name)):
            if not name or (label.endswith("(fast)") and name == main_name):
                continue
            llm = ChatClient(cfg, http, name)
            try:
                llm.preflight()
                api = "Responses" if llm.style == "responses" else "Chat Completions"
                all_ok &= _line(True, label, f"{llm.label} via the {api} API, {llm.usage['prompt_tokens']} tokens")
            except LLMError as err:
                all_ok &= _line(False, label, str(err))
    else:
        missing = {"openai": "OPENAI_API_KEY or OPENAI_MODEL",
                   "bedrock": "BEDROCK_API_KEY or BEDROCK_MODEL"}.get(
                       cfg.llm_provider, "AZURE_OPENAI_ENDPOINT, _API_KEY or _DEPLOYMENT")
        all_ok &= _line(False, provider, f"{missing} missing (LLM_PROVIDER={cfg.llm_provider})")

    if cfg.send_mode == "schedule":
        from . import scheduler, timezones
        from .outbox import Outbox
        from .sendtimes import SendTimesError, load_send_times
        try:
            all_ok &= _line(True, "send times", load_send_times(cfg.send_times_file).describe())
        except SendTimesError as err:
            all_ok &= _line(False, "send times", str(err))
        try:
            timezones.zone_table()
            local = scheduler.zone_name(timezones.local_zone())
            queued = Outbox(cfg.outbox_dir).bucket_counts()
            _line(True, "scheduler", f"your time zone {local}, online hours "
                  f"{scheduler.hours_text(cfg.scheduler_online_hours)}, {sum(queued.values())} email(s) queued")
        except timezones.TimeZoneDataError as err:
            all_ok &= _line(False, "time zones", str(err))

    sending = cfg.send_mode in ("send", "schedule") and not cfg.dry_run
    password = ""
    if cfg.save_to_imap and not cfg.dry_run and cfg.imap_username:
        password = cfg.imap_password or getpass.getpass(f"IITD mail password for {cfg.imap_username}: ")
        mailer = Mailer(cfg, password, need_sent=sending and cfg.save_sent_copy)
        try:
            folder = mailer.connect()
            detail = f"logged in, drafts folder '{folder}'"
            if sending and cfg.save_sent_copy:
                detail += f", sent folder '{mailer.sent_folder or 'not found'}'"
            all_ok &= _line(True, "IITD mailbox", detail)
        except MailboxError as err:
            all_ok &= _line(False, "IITD mailbox", str(err))
        finally:
            mailer.close()
    else:
        _line(None, "IITD mailbox", "DRY_RUN or SAVE_TO_IMAP=false or no IMAP_USERNAME")

    if sending:
        smtp_password = cfg.smtp_password or password or getpass.getpass(f"IITD mail password for {cfg.smtp_username}: ")
        label = "IITD SMTP (send mode)" if cfg.send_mode == "send" else "IITD SMTP (scheduler)"
        confirm = f", confirmation {'on' if cfg.send_confirm else 'OFF'}" if cfg.send_mode == "send" else ""
        try:
            Sender(cfg, smtp_password).check()
            all_ok &= _line(True, label, f"logged in to {cfg.smtp_host}:{cfg.smtp_port}; at most {cfg.max_sends_per_day} "
                                         f"sends a day, about {cfg.send_delay_seconds}s apart{confirm}")
        except SendError as err:
            all_ok &= _line(False, label, str(err))
    else:
        _line(None, "sending", "SEND_MODE=draft: every email is saved as a draft for you to send")

    oa = OpenAlex(http, cfg.openalex_api_key, cfg.api_contact_email)
    probes = [
        ("OpenAlex", lambda: oa.works_by_dois(["10.1167/tvst.14.12.8"])),
        ("arXiv", lambda: Arxiv(http).search("optical coherence tomography segmentation", "2025-01-01", 3)),
        ("Europe PMC", lambda: EuropePMC(http).search("optical coherence tomography segmentation", "2025-01-01", 5)),
        ("Crossref", lambda: Crossref(http, cfg.api_contact_email).search("optical coherence tomography segmentation", "2025-01-01", 20)),
    ]
    for label, probe in probes:
        name = label.lower().replace(" ", "")
        if name not in cfg.research_sources and label != "OpenAlex":
            _line(None, label, "not in RESEARCH_SOURCES")
            continue
        try:
            got = probe()
            detail = f"{len(got)} result(s)"
            if label == "OpenAlex" and oa.credits_remaining is not None:
                detail += f", {oa.credits_remaining} credits left today" + ("" if cfg.openalex_api_key else " (no API key)")
            all_ok &= _line(bool(got), label, detail)
        except (HttpError, NetworkError, ValueError, Exception) as err:
            all_ok &= _line(False, label, str(err))
    if cfg.web_search_provider != "none":
        web = WebSearch(http, cfg.web_search_provider, cfg.brave_api_key, cfg.tavily_api_key)
        hits = web.search('"Andreas Geiger" Tuebingen', n=3)
        if hits:
            _line(True, f"web search ({cfg.web_search_provider})", f"{len(hits)} result(s)")
        else:  # optional: emails still come from PDFs, ORCID and Europe PMC
            _line(None, f"web search ({cfg.web_search_provider})",
                  "not working right now (optional; for more emails set WEB_SEARCH_PROVIDER=tavily with a free TAVILY_API_KEY)")
    print("\nAll checks passed." if all_ok else "\nFix the FAIL lines above, then run the check again.")
    return 0 if all_ok else 1
