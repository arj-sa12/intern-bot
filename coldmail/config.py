"""Configuration loaded from pipeline/.env (values already exported in the shell take precedence)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from datetime import time
from pathlib import Path

from . import geo
from .sendtimes import SendTimesError, load_send_times, parse_hours

PIPELINE_DIR = Path(__file__).resolve().parent.parent
SEND_MODES = ("draft", "send", "schedule")
ACCOUNTS = ("iitd", "personal")  # sending accounts: IITD mail (SMTP_*) and an optional personal one (PERSONAL_*)
INSTITUTION_ID = re.compile(r"\bI\d{4,}\b")

VALID_SOURCES = ("openalex", "arxiv", "europepmc", "crossref", "semanticscholar")
VALID_SEARCH = ("duckduckgo", "brave", "tavily", "none")
VALID_API_STYLES = ("auto", "deployments", "v1", "responses", "full_url", "inference")
VALID_PROVIDERS = ("azure", "openai", "bedrock")
BEDROCK_DEFAULT_MODEL = "in.moonshotai.kimi-k3.1"
BEDROCK_DEFAULT_REGION = "ap-south-1"
DIFFICULTY_ORDER = {"easy": 0, "medium": 1, "hard": 2}


DEFAULT_CV_VERSIONS = ("medical-imaging:ml_vision,computer-vision:ml_vision,ml-systems:ml_vision,"
                       "computational-imaging:optics_imaging,optics-photonics:optics_imaging,"
                       "signal-electronics:electronics_signals,solar-energy:energy_materials,materials:energy_materials")


class ConfigError(Exception):
    pass


def _parse_mapping(text: str) -> dict[str, str]:
    mapping = {}
    for pair in text.split(","):
        key, sep, value = pair.partition(":")
        if sep and key.strip() and value.strip():
            mapping[key.strip().lower()] = value.strip()
    return mapping


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, val = line.partition("=")
        if not sep:
            continue
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        values[key] = val
    return values


class _Env:
    def __init__(self, file_values: dict[str, str]):
        self.file_values = file_values

    def str(self, key: str, default: str = "") -> str:
        value = os.environ.get(key)
        if value is None:
            value = self.file_values.get(key)
        value = (value or "").strip()
        return value if value else default

    def int(self, key: str, default: int) -> int:
        value = self.str(key)
        if not value:
            return default
        try:
            return int(value)
        except ValueError:
            raise ConfigError(f"{key} must be a whole number, got '{value}'") from None

    def float_or_none(self, key: str) -> float | None:
        value = self.str(key)
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            raise ConfigError(f"{key} must be a number, got '{value}'") from None

    def bool(self, key: str, default: bool) -> bool:
        value = self.str(key).lower()
        if not value:
            return default
        if value in ("1", "true", "yes", "y", "on"):
            return True
        if value in ("0", "false", "no", "n", "off"):
            return False
        raise ConfigError(f"{key} must be true or false, got '{value}'")

    def list(self, key: str, default: str = "") -> list[str]:
        value = self.str(key, default)
        return [v.strip().lower() for v in value.split(",") if v.strip()]

    def path(self, key: str, default: str, base: Path) -> Path:
        value = Path(self.str(key, default)).expanduser()
        return value if value.is_absolute() else (base / value).resolve()


@dataclass
class Config:
    env_path: Path
    base_dir: Path
    num_mails: int | None
    llm_provider: str
    # OpenAI API (LLM_PROVIDER=openai)
    openai_api_key: str
    openai_model: str
    openai_model_fast: str
    openai_base_url: str
    openai_api_style: str
    # Amazon Bedrock, OpenAI-compatible endpoint (LLM_PROVIDER=bedrock, or just fill in BEDROCK_API_KEY)
    bedrock_api_key: str
    bedrock_model: str
    bedrock_model_fast: str
    bedrock_region: str
    bedrock_base_url: str
    # Azure OpenAI (LLM_PROVIDER=azure)
    azure_endpoint: str
    azure_api_key: str
    azure_deployment: str
    azure_deployment_fast: str
    azure_api_version: str
    azure_api_style: str
    llm_temperature: float | None
    llm_reasoning_effort: str
    llm_max_output_tokens: int
    llm_timeout: int
    # discovery
    parallel_workers: int
    research_sources: list[str]
    openalex_api_key: str
    semantic_scholar_api_key: str
    api_contact_email: str
    web_search_provider: str
    brave_api_key: str
    tavily_api_key: str
    use_orcid: bool
    topics_file: Path
    topics_override: list[str]
    topics_per_run: int
    paper_max_age_months: int
    results_per_query: int
    max_pages_per_query: int
    screen_multiplier: int
    max_authors_per_paper: int
    pi_min_h_index: int
    pi_max_h_index: int
    pi_min_works: int
    institution_types: list[str]
    min_fit_score: int
    max_difficulty: str
    geo_filter: geo.GeoFilter
    location_weights: geo.GeoWeights
    institutions_excluded: list[str]  # parts of institution names
    institution_ids_excluded: frozenset[str]  # OpenAlex ids; an institution is out when it or a parent is listed
    require_email: bool
    seen_ttl_days: int
    no_email_retry_days: int
    # writing
    about_me_path: Path
    availability: str
    email_min_words: int
    email_max_words: int
    editor_max_rounds: int
    sender_name: str
    sender_email: str
    sign_off: str
    signature: str
    attach_cv: bool
    cv_path: Path
    cv_attachment_name: str
    cv_dir: Path
    cv_file_pattern: str
    cv_versions: dict[str, str]
    cv_default_version: str
    # mailbox
    save_to_imap: bool
    imap_host: str
    imap_port: int
    imap_username: str
    imap_password: str
    imap_drafts_folder: str
    imap_ca_file: str
    # sending
    send_mode: str
    send_confirm: bool
    max_sends_per_day: int
    send_delay_seconds: int
    save_sent_copy: bool
    smtp_host: str
    smtp_port: int
    smtp_security: str
    smtp_username: str
    smtp_password: str
    imap_sent_folder: str
    # personal sending account (optional; a bot that sends from it says so per email)
    personal_sender_email: str
    personal_smtp_host: str
    personal_smtp_port: int
    personal_smtp_security: str
    personal_smtp_username: str
    personal_smtp_password: str
    # scheduler (SEND_MODE=schedule)
    outbox_dir: Path
    send_times_file: Path
    scheduler_online_hours: list[tuple[time, time]]
    schedule_hold_minutes: int
    dry_run: bool
    data_dir: Path
    output_dir: Path
    log_level: str


def load_config(env_path: Path | None = None) -> Config:
    env_path = (env_path or PIPELINE_DIR / ".env").resolve()
    if not env_path.exists():
        raise ConfigError(f"config file not found: {env_path}")
    base = env_path.parent
    e = _Env(read_env_file(env_path))

    num = e.str("NUM_MAILS")
    try:
        num_mails = int(num) if num else None
    except ValueError:
        raise ConfigError(f"NUM_MAILS must be a whole number, got '{num}'") from None

    sources = e.list("RESEARCH_SOURCES", "openalex,arxiv,europepmc,crossref")
    bad = [s for s in sources if s not in VALID_SOURCES]
    if bad:
        raise ConfigError(f"RESEARCH_SOURCES has unknown source(s): {', '.join(bad)}. Valid: {', '.join(VALID_SOURCES)}")

    search = e.str("WEB_SEARCH_PROVIDER", "duckduckgo").lower()
    if search not in VALID_SEARCH:
        raise ConfigError(f"WEB_SEARCH_PROVIDER must be one of {', '.join(VALID_SEARCH)}")

    style = e.str("AZURE_OPENAI_API_STYLE", "auto").lower()
    if style not in VALID_API_STYLES:
        raise ConfigError(f"AZURE_OPENAI_API_STYLE must be one of {', '.join(VALID_API_STYLES)}")

    provider = e.str("LLM_PROVIDER", "azure").lower()
    if provider not in VALID_PROVIDERS:
        raise ConfigError(f"LLM_PROVIDER must be one of {', '.join(VALID_PROVIDERS)}")
    bedrock_key = e.str("BEDROCK_API_KEY")
    if bedrock_key:
        provider = "bedrock"  # a Bedrock key in the env wins; comment BEDROCK_API_KEY out to go back
    openai_style = e.str("OPENAI_API_STYLE", "responses").lower()
    if openai_style not in ("responses", "chat"):
        raise ConfigError("OPENAI_API_STYLE must be responses or chat")

    max_difficulty = e.str("MAX_DIFFICULTY", "medium").lower()
    if max_difficulty not in DIFFICULTY_ORDER:
        raise ConfigError("MAX_DIFFICULTY must be easy, medium or hard")

    try:
        geo_filter = geo.GeoFilter.from_names(
            e.list("COUNTRIES_INCLUDED"), e.list("COUNTRIES_EXCLUDED"),
            e.list("CONTINENTS_INCLUDED"), e.list("CONTINENTS_EXCLUDED"),
        )
    except ValueError as err:
        raise ConfigError(str(err)) from None
    try:
        location_weights = geo.GeoWeights.parse(e.str("LOCATION_WEIGHTS"))
    except ValueError as err:
        raise ConfigError(str(err)) from None

    topics_override = [t.strip() for t in e.str("TOPICS").split(";") if t.strip()]

    send_mode = e.str("SEND_MODE", "draft").lower()
    if send_mode not in SEND_MODES:
        raise ConfigError("SEND_MODE must be draft, send or schedule")
    try:
        online_hours = parse_hours(e.str("SCHEDULER_ONLINE_HOURS"))
    except SendTimesError as err:
        raise ConfigError(f"SCHEDULER_ONLINE_HOURS: {err}") from None
    smtp_security = e.str("SMTP_SECURITY", "ssl").lower()
    if smtp_security not in ("ssl", "starttls"):
        raise ConfigError("SMTP_SECURITY must be ssl or starttls")
    imap_password = e.str("IMAP_PASSWORD") or os.environ.get("IITD_PASS", "")
    personal_security = e.str("PERSONAL_SMTP_SECURITY", "ssl").lower()
    if personal_security not in ("ssl", "starttls"):
        raise ConfigError("PERSONAL_SMTP_SECURITY must be ssl or starttls")

    signature = e.str("SIGNATURE", r"Arjun Sarkar\nB.Tech, Engineering Physics\nIndian Institute of Technology Delhi")

    return Config(
        env_path=env_path,
        base_dir=base,
        num_mails=num_mails,
        llm_provider=provider,
        openai_api_key=e.str("OPENAI_API_KEY"),
        openai_model=e.str("OPENAI_MODEL"),
        openai_model_fast=e.str("OPENAI_MODEL_FAST"),
        openai_base_url=e.str("OPENAI_BASE_URL"),
        openai_api_style=openai_style,
        bedrock_api_key=bedrock_key,
        bedrock_model=e.str("BEDROCK_MODEL", BEDROCK_DEFAULT_MODEL),
        bedrock_model_fast=e.str("BEDROCK_MODEL_FAST"),
        bedrock_region=e.str("BEDROCK_REGION", BEDROCK_DEFAULT_REGION),
        bedrock_base_url=e.str("BEDROCK_BASE_URL"),
        azure_endpoint=e.str("AZURE_OPENAI_ENDPOINT"),
        azure_api_key=e.str("AZURE_OPENAI_API_KEY"),
        azure_deployment=e.str("AZURE_OPENAI_DEPLOYMENT"),
        azure_deployment_fast=e.str("AZURE_OPENAI_DEPLOYMENT_FAST"),
        azure_api_version=e.str("AZURE_OPENAI_API_VERSION", "2025-04-01-preview"),
        azure_api_style=style,
        llm_temperature=e.float_or_none("LLM_TEMPERATURE"),
        llm_reasoning_effort=e.str("LLM_REASONING_EFFORT").lower(),
        llm_max_output_tokens=e.int("LLM_MAX_OUTPUT_TOKENS", 6000),
        llm_timeout=e.int("LLM_TIMEOUT_SECONDS", 180),
        parallel_workers=max(1, e.int("PARALLEL_WORKERS", 4)),
        research_sources=sources,
        openalex_api_key=e.str("OPENALEX_API_KEY"),
        semantic_scholar_api_key=e.str("SEMANTIC_SCHOLAR_API_KEY"),
        api_contact_email=e.str("API_CONTACT_EMAIL"),
        web_search_provider=search,
        brave_api_key=e.str("BRAVE_API_KEY"),
        tavily_api_key=e.str("TAVILY_API_KEY"),
        use_orcid=e.bool("USE_ORCID", True),
        topics_file=e.path("TOPICS_FILE", "topics.txt", base),
        topics_override=topics_override,
        topics_per_run=max(1, e.int("TOPICS_PER_RUN", 8)),
        paper_max_age_months=max(1, e.int("PAPER_MAX_AGE_MONTHS", 18)),
        results_per_query=min(100, max(5, e.int("RESULTS_PER_QUERY", 20))),
        max_pages_per_query=max(1, e.int("MAX_PAGES_PER_QUERY", 3)),
        screen_multiplier=max(2, e.int("SCREEN_MULTIPLIER", 5)),
        max_authors_per_paper=max(2, e.int("MAX_AUTHORS_PER_PAPER", 15)),
        pi_min_h_index=e.int("PI_MIN_H_INDEX", 8),
        pi_max_h_index=e.int("PI_MAX_H_INDEX", 80),
        pi_min_works=e.int("PI_MIN_WORKS", 15),
        institution_types=e.list("INSTITUTION_TYPES", "education,facility,government,nonprofit,healthcare"),
        min_fit_score=e.int("MIN_FIT_SCORE", 7),
        max_difficulty=max_difficulty,
        geo_filter=geo_filter,
        location_weights=location_weights,
        institutions_excluded=[v for v in e.list("INSTITUTIONS_EXCLUDED") if not INSTITUTION_ID.fullmatch(v.upper())],
        institution_ids_excluded=_excluded_ids(e, base),
        require_email=e.bool("REQUIRE_EMAIL", True),
        seen_ttl_days=e.int("SEEN_TTL_DAYS", 60),
        no_email_retry_days=e.int("NO_EMAIL_RETRY_DAYS", 30),
        about_me_path=e.path("ABOUT_ME_PATH", "../about_me.txt", base),
        availability=e.str("AVAILABILITY", "mid-May to July 2027"),
        email_min_words=e.int("EMAIL_MIN_WORDS", 110),
        email_max_words=e.int("EMAIL_MAX_WORDS", 170),
        editor_max_rounds=max(1, e.int("EDITOR_MAX_ROUNDS", 2)),
        sender_name=e.str("SENDER_NAME", "Arjun Sarkar"),
        sender_email=e.str("SENDER_EMAIL"),
        sign_off=e.str("SIGN_OFF", "Best regards,"),
        signature=signature.replace("\\n", "\n"),
        attach_cv=e.bool("ATTACH_CV", True),
        cv_path=e.path("CV_PATH", "../../2024PH10553_it.pdf", base),
        cv_attachment_name=e.str("CV_ATTACHMENT_NAME", "arjun_cv.pdf"),
        cv_dir=e.path("CV_DIR", "../cv/out", base),
        cv_file_pattern=e.str("CV_FILE_PATTERN", "arjun_cv_{version}.pdf"),
        cv_versions=_parse_mapping(e.str("CV_VERSIONS", DEFAULT_CV_VERSIONS)),
        cv_default_version=e.str("CV_DEFAULT_VERSION", "general"),
        save_to_imap=e.bool("SAVE_TO_IMAP", True),
        imap_host=e.str("IMAP_HOST", "imap.iitd.ac.in"),
        imap_port=e.int("IMAP_PORT", 993),
        imap_username=e.str("IMAP_USERNAME"),
        imap_password=imap_password,
        imap_drafts_folder=e.str("IMAP_DRAFTS_FOLDER"),
        imap_ca_file=e.str("IMAP_CA_FILE"),
        send_mode=send_mode,
        send_confirm=e.bool("SEND_CONFIRM", True),
        max_sends_per_day=max(0, e.int("MAX_SENDS_PER_DAY", 15)),
        send_delay_seconds=max(0, e.int("SEND_DELAY_SECONDS", 90)),
        save_sent_copy=e.bool("SAVE_SENT_COPY", True),
        smtp_host=e.str("SMTP_HOST", "smtp.iitd.ac.in"),
        smtp_port=e.int("SMTP_PORT", 465 if smtp_security == "ssl" else 587),
        smtp_security=smtp_security,
        smtp_username=e.str("SMTP_USERNAME") or e.str("IMAP_USERNAME"),
        smtp_password=e.str("SMTP_PASSWORD") or imap_password,
        imap_sent_folder=e.str("IMAP_SENT_FOLDER"),
        personal_sender_email=e.str("PERSONAL_SENDER_EMAIL"),
        personal_smtp_host=e.str("PERSONAL_SMTP_HOST", "smtp.gmail.com"),
        personal_smtp_port=e.int("PERSONAL_SMTP_PORT", 465 if personal_security == "ssl" else 587),
        personal_smtp_security=personal_security,
        personal_smtp_username=e.str("PERSONAL_SMTP_USERNAME") or e.str("PERSONAL_SENDER_EMAIL"),
        personal_smtp_password=e.str("PERSONAL_SMTP_PASSWORD").replace(" ", ""),  # Gmail shows app passwords in groups
        outbox_dir=e.path("OUTBOX_DIR", "data/outbox", base),
        send_times_file=e.path("SEND_TIMES_FILE", "send_times.txt", base),
        scheduler_online_hours=online_hours,
        schedule_hold_minutes=max(0, e.int("SCHEDULE_HOLD_MINUTES", 30)),
        dry_run=e.bool("DRY_RUN", False),
        data_dir=e.path("DATA_DIR", "data", base),
        output_dir=e.path("OUTPUT_DIR", "output", base),
        log_level=e.str("LOG_LEVEL", "INFO").upper(),
    )


def validate(cfg: Config, *, need_llm: bool = True, need_mailbox: bool = True) -> list[str]:
    problems = []
    if need_llm and cfg.llm_provider == "bedrock":
        if not cfg.bedrock_api_key:
            problems.append("BEDROCK_API_KEY is empty (LLM_PROVIDER=bedrock)")
        if not cfg.bedrock_model:
            problems.append("BEDROCK_MODEL is empty (LLM_PROVIDER=bedrock)")
        if cfg.bedrock_base_url and not cfg.bedrock_base_url.startswith("https://"):
            problems.append("BEDROCK_BASE_URL should start with https://")
    elif need_llm and cfg.llm_provider == "openai":
        if not cfg.openai_api_key:
            problems.append("OPENAI_API_KEY is empty (LLM_PROVIDER=openai)")
        if not cfg.openai_model:
            problems.append("OPENAI_MODEL is empty (LLM_PROVIDER=openai)")
    elif need_llm:
        for key, value in (("AZURE_OPENAI_ENDPOINT", cfg.azure_endpoint), ("AZURE_OPENAI_API_KEY", cfg.azure_api_key)):
            if not value:
                problems.append(f"{key} is empty")
        if not cfg.azure_deployment and cfg.azure_api_style not in ("full_url",):
            problems.append("AZURE_OPENAI_DEPLOYMENT is empty")
        if cfg.azure_endpoint and not cfg.azure_endpoint.startswith("https://"):
            problems.append("AZURE_OPENAI_ENDPOINT should start with https://")
    if not cfg.about_me_path.exists():
        problems.append(f"ABOUT_ME_PATH not found: {cfg.about_me_path}")
    if cfg.attach_cv:
        if cfg.cv_dir.exists():
            for version in sorted(set(cfg.cv_versions.values()) | {cfg.cv_default_version}):
                path = cfg.cv_dir / cfg.cv_file_pattern.format(version=version)
                if not path.exists():
                    problems.append(f"CV version '{version}' not found: {path} (run cv/build_cvs.py)")
        elif not cfg.cv_path.exists():
            problems.append(f"neither CV_DIR ({cfg.cv_dir}) nor CV_PATH ({cfg.cv_path}) exists (or set ATTACH_CV=false)")
    if not cfg.topics_override and not cfg.topics_file.exists():
        problems.append(f"TOPICS_FILE not found: {cfg.topics_file}")
    if cfg.email_min_words >= cfg.email_max_words:
        problems.append("EMAIL_MIN_WORDS must be smaller than EMAIL_MAX_WORDS")
    if need_mailbox and cfg.save_to_imap and not cfg.dry_run:
        if not cfg.imap_username:
            problems.append("IMAP_USERNAME is empty (or set DRY_RUN=true)")
        if not cfg.sender_email:
            problems.append("SENDER_EMAIL is empty (your IITD address, used in the From line)")
    if cfg.smtp_port == 25 and "iitd.ac.in" in cfg.smtp_host:
        problems.append("SMTP_PORT=25 no longer works at IITD (the Computer Services Centre closed it): "
                        "use 587 with SMTP_SECURITY=starttls, or 465 with SMTP_SECURITY=ssl")
    if cfg.send_mode in ("send", "schedule") and not cfg.dry_run:
        mode = f"SEND_MODE={cfg.send_mode}"
        if not cfg.sender_email:
            problems.append(f"{mode} needs SENDER_EMAIL")
        if not cfg.smtp_username:
            problems.append(f"{mode} needs SMTP_USERNAME (or IMAP_USERNAME)")
        if not cfg.require_email:
            problems.append(f"{mode} needs REQUIRE_EMAIL=true")
    if cfg.send_mode == "schedule":
        try:
            load_send_times(cfg.send_times_file)
        except SendTimesError as err:
            problems.append(str(err))
    if cfg.web_search_provider == "brave" and not cfg.brave_api_key:
        problems.append("WEB_SEARCH_PROVIDER=brave needs BRAVE_API_KEY")
    if cfg.web_search_provider == "tavily" and not cfg.tavily_api_key:
        problems.append("WEB_SEARCH_PROVIDER=tavily needs TAVILY_API_KEY")
    if cfg.pi_min_h_index > cfg.pi_max_h_index:
        problems.append("PI_MIN_H_INDEX is larger than PI_MAX_H_INDEX")
    return problems


def _excluded_ids(e: _Env, base: Path) -> frozenset[str]:
    """OpenAlex institution ids in INSTITUTIONS_EXCLUDED, plus every id in the files of INSTITUTIONS_EXCLUDED_FILES
    (another bot's list of institutes, so the two never overlap; lines starting with # are skipped)."""
    ids = {v.upper() for v in e.list("INSTITUTIONS_EXCLUDED") if INSTITUTION_ID.fullmatch(v.upper())}
    for name in e.list("INSTITUTIONS_EXCLUDED_FILES"):
        path = Path(name).expanduser()
        path = path if path.is_absolute() else (base / path).resolve()
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            raise ConfigError(f"INSTITUTIONS_EXCLUDED_FILES: cannot read {path}") from None
        for line in text.splitlines():
            ids.update(INSTITUTION_ID.findall(line.split("#", 1)[0]))
    return frozenset(ids)


def account_config(cfg: Config, account: str) -> Config:
    """The settings that send from one account: `iitd` is the config itself; `personal` swaps in the PERSONAL_*
    SMTP server and address. That server files its own copy in Sent, and IITD's CA file does not apply to it."""
    if account in ("", "iitd"):
        return cfg
    if account != "personal":
        raise ConfigError(f"unknown sending account '{account}' (use {' or '.join(ACCOUNTS)})")
    return replace(cfg, sender_email=cfg.personal_sender_email, smtp_host=cfg.personal_smtp_host,
                   smtp_port=cfg.personal_smtp_port, smtp_security=cfg.personal_smtp_security,
                   smtp_username=cfg.personal_smtp_username, smtp_password=cfg.personal_smtp_password,
                   imap_ca_file="", save_sent_copy=False, save_to_imap=False)


def account_problems(cfg: Config, account: str) -> list[str]:
    if account in ("", "iitd"):
        return []
    if account != "personal":
        return [f"unknown sending account '{account}' (use {' or '.join(ACCOUNTS)})"]
    found = []
    if not cfg.personal_sender_email:
        found.append("PERSONAL_SENDER_EMAIL is empty (the address the personal emails come from)")
    if not cfg.personal_smtp_password:
        found.append("PERSONAL_SMTP_PASSWORD is empty (for Gmail: an app password, myaccount.google.com/apppasswords)")
    return found


def cv_for(cfg: Config, topic_tag: str) -> tuple[Path, str]:
    """The CV version for a research topic: (path, version name). Falls back to the default version,
    then to the single CV_PATH file."""
    if cfg.cv_dir.exists():
        for version in (cfg.cv_versions.get((topic_tag or "").lower()), cfg.cv_default_version):
            if version:
                path = cfg.cv_dir / cfg.cv_file_pattern.format(version=version)
                if path.exists():
                    return path, version
    return cfg.cv_path, "original"


def load_topics(cfg: Config) -> list[tuple[str, str]]:
    """Returns (tag, query) pairs. Lines in topics.txt look like `tag | search query`."""
    lines = cfg.topics_override or cfg.topics_file.read_text(encoding="utf-8").splitlines()
    topics = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tag, sep, query = line.partition("|")
        if not sep:
            tag, query = "general", line
        tag, query = tag.strip().lower() or "general", query.strip()
        if query:
            topics.append((tag, query))
    return topics
