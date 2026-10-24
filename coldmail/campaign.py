"""Shared parts of the campaign bots (../target_institutes, ../tiip): each one reuses this package's agents, reads
this folder's .env for keys and the mailbox, and queues into this outbox, so the one scheduler sends everything.

A bot keeps its own settings.env. The shared loader reads this process's environment before its own file, so the
bot's values reach it through os.environ and no key or password is copied into the bot's folder.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

from .config import ACCOUNTS, Config, ConfigError, account_config, account_problems, load_config, read_env_file
from .outbox import Outbox
from .sendtimes import SendTimesError, custom_rule, describe_rule
from .store import Store

PIPELINE_DIR = Path(__file__).resolve().parent.parent
# the code a running scheduler must have loaded for the bots' per-email windows and accounts
SCHEDULER_CODE = ("coldmail/scheduler.py", "coldmail/sendtimes.py", "coldmail/config.py", "coldmail/outbox.py",
                  "coldmail/agents/mailer.py")


@dataclass
class BotBase:
    """Settings every campaign bot has (on top of the shared Config)."""
    shared_env: Path
    shared_draftbin: Path  # the main bot's draftbin: every bot skips anyone any of them has written to
    campaign: str
    bucket: str  # outbox folder: data/outbox/queue/<bucket>/
    priority_weight: float
    draft_workers: int
    account: str  # iitd or personal
    send_window: dict | None  # the emails' own send window for the scheduler, or None for the country's
    cv_links: dict[str, str]  # CV version -> link; empty means the CV is attached
    cv_attach_too: bool


BASE_KEYS = ("SHARED_ENV", "CAMPAIGN", "BUCKET", "PRIORITY_WEIGHT", "DRAFT_WORKERS", "SEND_FROM", "SEND_WINDOW",
             "SEND_SECOND_WINDOW", "SEND_DAYS", "CV_LINK", "CV_LINKS", "CV_ATTACH_TOO")


def number(values: dict, key: str, default, kind=int):
    raw = (values.get(key) or "").strip()
    if not raw:
        return default
    try:
        return kind(raw)
    except ValueError:
        raise ConfigError(f"{key} in settings.env must be a number, got '{raw}'") from None


def flag(values: dict, key: str, default: bool) -> bool:
    raw = (values.get(key) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{key} in settings.env must be true or false, got '{raw}'")


def parse_links(text: str) -> dict[str, str]:
    """CV_LINKS: `version:url, version:url` (a bare url counts for every version)."""
    links = {}
    for part in re.split(r",\s*(?=[\w-]+:https?://|https?://)", text or ""):
        part = part.strip()
        if not part:
            continue
        version, sep, url = part.partition(":")
        if version.lower() in ("http", "https"):
            version, url = "*", part
        if not url.startswith(("http://", "https://")):
            raise ConfigError(f"CV_LINKS: '{part}' should look like general:https://drive.google.com/...")
        links[version.strip().lower() or "*"] = url.strip()
    return links


def load_bot(settings_path: Path, own_keys: tuple[str, ...], path_keys: tuple[str, ...],
             defaults: dict[str, str]) -> tuple[Config, BotBase, dict[str, str]]:
    """The shared Config with the bot's settings.env on top, the common bot settings, and the bot's own values."""
    settings_path = settings_path.resolve()
    if not settings_path.exists():
        raise ConfigError(f"settings file not found: {settings_path}")
    own = read_env_file(settings_path)
    for key in path_keys:
        if own.get(key):
            path = Path(own[key]).expanduser()
            own[key] = str(path if path.is_absolute() else (settings_path.parent / path).resolve())

    shared_env = Path(own.get("SHARED_ENV") or PIPELINE_DIR / ".env").expanduser()
    if not shared_env.is_absolute():
        shared_env = (settings_path.parent / shared_env).resolve()
    if not shared_env.exists():
        raise ConfigError(f"the main bot's settings were not found: {shared_env}")
    # the main bot's data folder, read before this bot's DATA_DIR replaces it
    main_data = Path(os.environ.get("MAIN_DATA_DIR") or read_env_file(shared_env).get("DATA_DIR") or "data").expanduser()
    if not main_data.is_absolute():
        main_data = (shared_env.parent / main_data).resolve()

    skip = set(BASE_KEYS) | set(own_keys)
    for key, value in own.items():
        if key not in skip and key not in os.environ:
            os.environ[key] = value
    cfg = load_config(shared_env)
    if cfg.send_mode == "send":
        raise ConfigError("SEND_MODE=send is not used by the campaign bots; set SEND_MODE=schedule (the scheduler "
                          "sends) or SEND_MODE=draft (IITD Drafts folder) in settings.env")

    account = (own.get("SEND_FROM") or "iitd").strip().lower()
    if account not in ACCOUNTS:
        raise ConfigError(f"SEND_FROM must be {' or '.join(ACCOUNTS)}, got '{account}'")
    if account != "iitd":
        found = account_problems(cfg, account)
        if found:
            raise ConfigError(f"SEND_FROM={account}: " + "; ".join(found) + f" (in {shared_env})")
        if cfg.send_mode != "schedule":
            raise ConfigError(f"SEND_FROM={account} needs SEND_MODE=schedule (Drafts go to the IITD mailbox)")

    window = None
    if (own.get("SEND_WINDOW") or "").strip():
        window = {"best": own["SEND_WINDOW"].strip(), "second": (own.get("SEND_SECOND_WINDOW") or "").strip(),
                  "days": (own.get("SEND_DAYS") or "mon-fri").strip()}
        try:
            custom_rule(window)
        except SendTimesError as err:
            raise ConfigError(f"SEND_WINDOW / SEND_DAYS in settings.env: {err}") from None

    links = parse_links(own.get("CV_LINKS") or "")
    if (own.get("CV_LINK") or "").strip():
        links.setdefault("*", parse_links(own["CV_LINK"].strip()).get("*", own["CV_LINK"].strip()))
    attach_too = flag(own, "CV_ATTACH_TOO", False)

    # the From line and Message-ID follow the account; the IITD mailbox is not needed for a personal one
    cfg = account_config(cfg, account)
    if links and not attach_too:
        cfg = replace(cfg, attach_cv=False)

    base = BotBase(
        shared_env=shared_env,
        shared_draftbin=main_data / "draftbin.json",
        campaign=own.get("CAMPAIGN") or defaults["CAMPAIGN"],
        bucket=own.get("BUCKET") or defaults["BUCKET"],
        priority_weight=number(own, "PRIORITY_WEIGHT", float(defaults.get("PRIORITY_WEIGHT", "1.5")), float),
        draft_workers=max(1, number(own, "DRAFT_WORKERS", 2)),
        account=account,
        send_window=window,
        cv_links=links,
        cv_attach_too=attach_too,
    )
    return cfg, base, own


def cv_link(base: BotBase, version: str) -> str:
    return base.cv_links.get((version or "").lower()) or base.cv_links.get("general") or base.cv_links.get("*") or ""


def window_text(base: BotBase) -> str:
    return describe_rule(custom_rule(base.send_window)) + " their time" if base.send_window else "their country's window"


class SharedStore(Store):
    """The bot's own seen.json with the main bot's draftbin; every entry is tagged with the campaign, plus any
    fields the bot set for that person in `tags` (keyed by OpenAlex author id)."""

    def __init__(self, data_dir: Path, draftbin_path: Path, campaign: str):
        super().__init__(data_dir, draftbin_path)
        self.campaign = campaign
        self.tags: dict[str, dict] = {}

    def add_draft(self, entry: dict, pi, paper, email: str) -> None:
        extra = self.tags.get(pi.openalex_id or "", {})
        super().add_draft(dict(entry, campaign=self.campaign, **extra), pi, paper, email)


# ---- the running scheduler -------------------------------------------------------------------------------------
def _process_start(pid: int) -> float | None:
    """Start time of a process (seconds since the epoch), from /proc on Linux."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        ticks = int(fields[19])  # field 22 of the file; the first two are cut off above
        boot = next(float(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime"))
        return boot + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def scheduler_state(cfg: Config) -> tuple[str | None, bool]:
    """(PID of the running scheduler or None, True if it started before its code last changed, so it lacks
    the newer features until it is restarted)."""
    try:
        pid = int((cfg.outbox_dir / "scheduler.lock").read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None, False
    started = _process_start(pid)
    newest = max((PIPELINE_DIR / f).stat().st_mtime for f in SCHEDULER_CODE if (PIPELINE_DIR / f).exists())
    return str(pid), bool(started and started < newest)


def scheduler_blocker(cfg: Config, base: BotBase) -> str:
    """Why emails must not be queued right now ('' if fine): a scheduler that started before the code for per-email
    windows and accounts would send them at the country's times, or from the wrong account."""
    if cfg.send_mode != "schedule" or not (base.send_window or base.account != "iitd"):
        return ""
    pid, stale = scheduler_state(cfg)
    if not stale:
        return ""
    return (f"the scheduler that is running (process {pid}) started before its code was updated, so it would "
            f"ignore this bot's {'send window' if base.send_window else 'sending account'}. Restart it first: "
            f"Ctrl+C in its terminal, then `python3 scheduler.py` in {cfg.base_dir}")


def list_campaign(cfg: Config, base: BotBase, what: str) -> int:
    """`run.py --list`: everyone this bot has written to and what the scheduler did with each email."""
    entries = [e for e in Store(cfg.data_dir, base.shared_draftbin).entries() if e.get("campaign") == base.campaign]
    status = Outbox(cfg.outbox_dir).status_by_message_id()
    labels = {"sent": "SENT ", "queue": "queue", "failed": "FAIL ", "cancelled": "cancl", "drafted": "draft"}
    if not entries:
        print("This bot has not written to anyone yet.")
        return 0
    for e in entries:
        how = labels.get(status.get(e.get("message_id") or "") or e.get("delivery") or "draft", "draft")
        print(f"{e.get('drafted_at', '')[:10]}  {how}  {e.get('prof_name', '')} <{e.get('prof_email', '')}>  "
              f"{e.get('institution', '')}  fit {e.get('fit_score')}\n                   {e.get('paper_title', '')[:100]}")
    states = [status.get(e.get("message_id") or "") for e in entries]
    print(f"\n{len(entries)} {what}: {states.count('sent')} sent, {states.count('queue')} still queued. "
          f"Cancel one before it goes: cd {cfg.base_dir} && python3 scheduler.py --cancel EMAIL")
    return 0
