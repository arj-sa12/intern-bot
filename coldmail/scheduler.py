"""Scheduler: sends the emails waiting in the outbox at a good local time for each professor.

No LLM calls. It reads data/outbox/queue/<bucket>/, plans every email into its professor's local send
window from send_times.txt (or the email's own window, when the bot that wrote it set one) and sends it
over IITD SMTP (or the personal account, for emails marked so), keeping MAX_SENDS_PER_DAY and the gap
between sends. A slot that is missed (laptop asleep, VPN off) rolls over to the next good window: an email
is never sent outside its window.
"""

from __future__ import annotations

import hashlib
import imaplib
import json
import logging
import os
import random
import sys
import time
import zoneinfo
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time as clock, timedelta, timezone, tzinfo
from email.utils import formatdate
from pathlib import Path

from . import geo, timezones
from .agents.mailer import Mailer, MailboxError, SendError, Sender
from .config import ConfigError, account_config, account_problems
from .outbox import EPOCH, Outbox, QueuedEmail, file_sha256, now_iso
from .sendtimes import Rule, SendTimes, SendTimesError, Window, custom_rule, describe_rule, load_send_times

log = logging.getLogger("coldmail.scheduler")

UTC = timezone.utc
WORKDAY = Window(clock(9, 0), clock(16, 30))  # last resort when neither window ever meets your online hours
MIN_SEGMENT = timedelta(minutes=10)
HORIZON_DAYS = 60
POLL_SECONDS = 60  # how often the outbox is checked for new or removed emails
NETWORK_RETRY = timedelta(minutes=5)
TEMPORARY_RETRY = timedelta(minutes=15)
MAX_TEMPORARY_FAILURES = 3


class SchedulerStop(Exception):
    pass


@dataclass(frozen=True)
class Slot:
    at: datetime  # when to send (UTC)
    window_end: datetime  # never sent after this (UTC)
    kind: str  # best | second | workday


def _fraction(key: str) -> float:
    """Stable spot (0..1) inside a window for one email, so emails spread out and never land on the hour."""
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF


def zone_of(item: QueuedEmail) -> zoneinfo.ZoneInfo:
    for name in (item.timezone, timezones.zone_for(item.country_code)[0]):
        try:
            return zoneinfo.ZoneInfo(name)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            continue
    return zoneinfo.ZoneInfo("UTC")


def place_of(item: QueuedEmail) -> str:
    return geo.country_name(item.country_code) or item.meta.get("country") or "unknown country"


def account_of(item: QueuedEmail) -> str:
    """The account an email goes out from: iitd (default) or personal (its From line was written for that)."""
    return str(item.meta.get("account") or "iitd").lower()


def account_label(account: str, cfg) -> str:
    return "IITD SMTP" if account == "iitd" else f"{account} account ({cfg.personal_smtp_host})"


def own_rule(item: QueuedEmail) -> Rule | None:
    """The email's own send window, if the bot that wrote it set one (an unreadable one falls back to the country's)."""
    spec = item.meta.get("send_window")
    if not spec:
        return None
    try:
        return custom_rule(spec)
    except SendTimesError as err:
        log.warning("%s: its own send window is unreadable (%s); using the country's window", item.id, err)
        return None


class Planner:
    """Gives each queued email the first free slot in its professor's send windows. Higher priority
    (fit x location weight) is planned first, so it gets the earlier days when the daily limit bites."""

    def __init__(self, times: SendTimes, *, cap: int, online: list[tuple[clock, clock]], local_tz: tzinfo,
                 hold: timedelta):
        self.times = times
        self.cap = cap
        self.online = online
        self.local_tz = local_tz
        self.hold = hold

    def day_of(self, moment: datetime) -> date:
        """The day a send counts toward: your own calendar day."""
        return moment.astimezone(self.local_tz).date()

    def earliest(self, item: QueuedEmail, now: datetime) -> datetime:
        return max(now, item.created_at + self.hold, item.retry_after or now)

    def plan(self, items: list[QueuedEmail], now: datetime, sent_by_day: Counter,
             previous: dict[str, Slot | None] | None = None) -> dict[str, Slot | None]:
        used = Counter(sent_by_day)
        plans: dict[str, Slot | None] = {}
        for item in sorted(items, key=lambda i: (-i.priority, i.created_at, i.id)):
            slot = (previous or {}).get(item.id)
            not_before = max(item.created_at + self.hold, item.retry_after or EPOCH)
            keep = (slot is not None and slot.window_end > now and slot.at >= not_before
                    and used[self.day_of(slot.at)] < self.cap)
            if not keep:
                slot = self.first_slot(item, now, used)
            plans[item.id] = slot
            if slot:
                used[self.day_of(slot.at)] += 1
        return plans

    def first_slot(self, item: QueuedEmail, now: datetime, used: Counter) -> Slot | None:
        tz = zone_of(item)
        start = self.earliest(item, now)
        kinds, online = self._kinds(item, tz, start)
        return self._search(item, tz, start, used, kinds, online)

    def _kinds(self, item: QueuedEmail, tz, start: datetime) -> tuple[tuple[str, ...], bool]:
        """Best and second window; if neither ever meets your online hours, also the plain working day;
        if even that never does, the online hours are ignored."""
        if not self.online:
            return ("best", "second"), False
        for kinds in (("best", "second"), ("best", "second", "workday")):
            if self._search(item, tz, start, None, kinds, True, days=14):
                return kinds, True
        return ("best", "second"), False

    def _window(self, code: str, day: date, kind: str, rule: Rule | None = None) -> Window | None:
        rule = rule or self.times.rule(code)
        if kind == "best":
            return rule.best
        if kind == "second":
            return None if self.times.is_last_workday(code, day, rule) else rule.second  # no Friday afternoons
        return WORKDAY

    def _search(self, item, tz, start: datetime, used: Counter | None, kinds, online: bool,
                days: int = HORIZON_DAYS) -> Slot | None:
        code = item.country_code
        rule = own_rule(item)  # None: the country's rule
        day = start.astimezone(tz).date()
        for _ in range(days):
            if not self.times.is_day_off(code, day, rule):
                for kind in kinds:
                    window = self._window(code, day, kind, rule)
                    if not window:
                        continue
                    for lo, hi in self._segments(tz, day, window, online):
                        if hi - max(lo, start) < MIN_SEGMENT:
                            continue  # over, or too little of it left
                        # the email's own minute in the whole window, so every run plans the same slot;
                        # if that minute has already passed, it is due right away
                        span = hi - lo
                        at = max(lo + (span - min(timedelta(minutes=5), span / 3)) * _fraction(item.id), start)
                        if used is None or used[self.day_of(at)] < self.cap:
                            return Slot(at, hi, kind)
            day += timedelta(days=1)
        return None

    def _segments(self, tz, day: date, window: Window, online: bool):
        lo = datetime.combine(day, window.start, tzinfo=tz).astimezone(UTC)
        hi = datetime.combine(day, window.end, tzinfo=tz).astimezone(UTC)
        pieces = self._online_overlap(lo, hi) if online and self.online else [(lo, hi)]
        return [(a, b) for a, b in pieces if b - a >= MIN_SEGMENT]

    def _online_overlap(self, lo: datetime, hi: datetime) -> list[tuple[datetime, datetime]]:
        pieces = set()
        first = lo.astimezone(self.local_tz).date() - timedelta(days=1)
        for offset in range(3):
            day = first + timedelta(days=offset)
            for on, off in self.online:
                a = datetime.combine(day, on, tzinfo=self.local_tz).astimezone(UTC)
                b = datetime.combine(day if off > on else day + timedelta(days=1), off,
                                     tzinfo=self.local_tz).astimezone(UTC)
                a, b = max(a, lo), min(b, hi)
                if b > a:
                    pieces.add((a, b))
        return sorted(pieces)


def pipeline_sends(cfg) -> Counter:
    """Emails sent by run.py itself (SEND_MODE=send) per day; they count toward the same daily limit."""
    try:
        state = json.loads((cfg.data_dir / "seen.json").read_text(encoding="utf-8")).get("state") or {}
        return Counter({date.fromisoformat(k): int(v) for k, v in (state.get("sent_per_day") or {}).items()})
    except (OSError, ValueError, TypeError, AttributeError):
        return Counter()


def make_planner(cfg, times: SendTimes, local_tz: tzinfo) -> Planner:
    return Planner(times, cap=cfg.max_sends_per_day, online=cfg.scheduler_online_hours, local_tz=local_tz,
                   hold=timedelta(minutes=cfg.schedule_hold_minutes))


def hours_text(hours) -> str:
    return ", ".join(f"{a:%H:%M}-{b:%H:%M}" for a, b in hours) or "any time"


def zone_name(tz: tzinfo) -> str:
    return getattr(tz, "key", None) or datetime.now(tz).tzname() or str(tz)


class RunLock:
    """Only one scheduler may run per outbox, or emails could go out twice."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+", encoding="utf-8")
        try:
            import fcntl
        except ImportError:  # not Linux or macOS: no protection, but nothing breaks
            return True
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            self.handle = None
            return False
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(str(os.getpid()))
        self.handle.flush()
        return True

    def holder(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8").strip() or "?"
        except OSError:
            return "?"

    def release(self) -> None:
        if self.handle:
            self.handle.close()
            self.handle = None


class Scheduler:
    def __init__(self, cfg, password: str, *, now=None, sleep=None):
        self.cfg = cfg
        self.outbox = Outbox(cfg.outbox_dir)
        self.local_tz = timezones.local_zone()
        self.sender = Sender(cfg, cfg.smtp_password or password, pace=False)
        self.senders: dict[str, Sender] = {"iitd": self.sender}  # the personal one is made when first needed
        self.disabled: dict[str, str] = {}  # account -> why its emails wait (login refused, settings missing)
        self.mailer = Mailer(cfg, cfg.imap_password or password, need_sent=cfg.save_sent_copy) \
            if cfg.save_to_imap and cfg.imap_username else None
        self.now = now or (lambda: datetime.now(UTC))
        self.sleep = sleep or time.sleep
        self.plans: dict[str, Slot | None] = {}
        self.times: SendTimes | None = None
        self.next_send_at: datetime | None = None
        self.down_until: dict[str, datetime] = {}  # account -> server unreachable until then
        self.warned: set[str] = set()  # accounts whose "unreachable" warning was logged
        self.due_left = 0
        self.sent_count = 0
        self.sent_ids: set[str] = set()

    @property
    def network_down_until(self) -> datetime | None:
        return min(self.down_until.values(), default=None)

    def _sender(self, account: str) -> Sender | None:
        if account in self.senders:
            return self.senders[account]
        if account in self.disabled:
            return None
        found = account_problems(self.cfg, account)
        if found:
            self._disable(account, "; ".join(found) + " in .env")
            return None
        try:
            settings = account_config(self.cfg, account)
        except ConfigError as err:
            self._disable(account, str(err))
            return None
        self.senders[account] = Sender(settings, settings.smtp_password, pace=False)
        return self.senders[account]

    def _disable(self, account: str, why: str) -> None:
        self.disabled[account] = why
        waiting = sum(1 for i in self.outbox.queued() if account_of(i) == account)
        log.error("Emails from the %s account cannot be sent: %s. Its %d email(s) stay queued; fix it and start the "
                  "scheduler again. Everything else goes out as usual.", account, why, waiting)

    def _usable(self, account: str, now: datetime) -> bool:
        if account in self.disabled:
            return False
        until = self.down_until.get(account)
        return not until or now >= until

    # ---- planning --------------------------------------------------------------------------------
    def sent_by_day(self) -> Counter:
        return self.outbox.sent_counts(self.local_tz) + pipeline_sends(self.cfg)

    def replan(self, items: list[QueuedEmail], now: datetime) -> None:
        times = load_send_times(self.cfg.send_times_file)  # picks up edits to send_times.txt
        previous = self.plans if times is self.times else {}
        if self.times is not None and times is not self.times:
            log.info("send_times.txt changed: planning every email again")
        self.times = times
        plans = make_planner(self.cfg, times, self.local_tz).plan(items, now, self.sent_by_day(), previous)
        changed = [i for i in items if plans.get(i.id) != self.plans.get(i.id)]
        self.plans = plans
        self._log_plans(changed)

    def describe(self, item: QueuedEmail, slot: Slot | None) -> str:
        who = f"{item.meta.get('to_name') or ''} <{item.to_email}>".strip()
        if slot is None:
            return f"{who} ({place_of(item)}): no slot found in the next {HORIZON_DAYS} days"
        yours = slot.at.astimezone(self.local_tz)
        theirs = slot.at.astimezone(zone_of(item))
        extra = "" if slot.kind == "best" else f", {slot.kind} window"
        rule = own_rule(item)
        extra += f", own window {describe_rule(rule)}" if rule else ""
        extra += f", from {account_of(item)}" if account_of(item) != "iitd" else ""
        return (f"{yours:%a %d %b %H:%M} your time = {theirs:%H:%M} in {place_of(item)}{extra}: {who}")

    def _log_plans(self, changed: list[QueuedEmail]) -> None:
        if not changed:
            return
        changed.sort(key=lambda i: self.plans[i.id].at if self.plans.get(i.id) else datetime.max.replace(tzinfo=UTC))
        if len(changed) > 12:
            log.info("planned %d email(s); the first ones:", len(changed))
        for item in changed[:12]:
            log.info("  planned: %s", self.describe(item, self.plans.get(item.id)))

    # ---- one pass ----------------------------------------------------------------------------------
    def tick(self) -> datetime:
        """Plans the queue, sends what is due now and returns when to look again."""
        now = self.now()
        items = self.outbox.queued()
        self.replan(items, now)
        due = sorted((i for i in items if (s := self.plans.get(i.id)) and s.at <= now < s.window_end),
                     key=lambda i: self.plans[i.id].at)
        try:
            for item in due:
                now = self.now()
                slot = self.plans[item.id]
                if now >= slot.window_end:
                    continue  # missed; planned again on the next pass
                if not self._usable(account_of(item), now):
                    continue  # that account's server is unreachable or refused the login; the others go on
                if self.next_send_at and now < self.next_send_at:
                    break
                if self.sent_by_day()[now.astimezone(self.local_tz).date()] >= self.cfg.max_sends_per_day:
                    break
                if item.id in self.sent_ids or not self.outbox.still_queued(item):
                    continue  # cancelled or moved meanwhile
                self.send_one(item, slot, now)
        finally:
            if self.mailer:
                self.mailer.close()  # IMAP connections time out when idle; open one per pass
        now = self.now()
        self.due_left = sum(1 for i in self.outbox.queued()
                            if (s := self.plans.get(i.id)) and s.at <= now < s.window_end and account_of(i) not in self.disabled)
        wake = [now + timedelta(seconds=POLL_SECONDS)]
        wake += [s.at for s in self.plans.values() if s and s.at > now]
        if self.due_left:
            wake += [t for t in (self.next_send_at, self.network_down_until) if t and t > now]
        return min(wake)

    # ---- sending -------------------------------------------------------------------------------------
    def send_one(self, item: QueuedEmail, slot: Slot, now: datetime) -> None:
        account = account_of(item)
        sender = self._sender(account)
        if sender is None:
            return
        msg = item.message()
        new_cv = self._refresh_cv(item, msg)
        del msg["Date"]
        msg["Date"] = formatdate(now.timestamp(), localtime=True)
        try:
            sender.send(msg, item.to_email)
        except SendError as err:
            self._failed(item, msg, err, now, account)
            return
        if account in self.warned:
            log.info("%s is reachable again", account_label(account, self.cfg))
            self.warned.discard(account)
        self.down_until.pop(account, None)
        self.next_send_at = now + timedelta(seconds=self.cfg.send_delay_seconds * random.uniform(0.6, 1.4))
        self.sent_ids.add(item.id)  # never twice, even if the move below fails
        theirs = now.astimezone(zone_of(item))
        try:
            self.outbox.move(item, "sent", sent_at=now.isoformat(timespec="seconds"),
                             sent_local=f"{theirs:%a %d %b %H:%M} {zone_of(item).key}", window=slot.kind,
                             cv_updated_before_send=new_cv)
        except OSError as err:
            raise SchedulerStop(f"sent to {item.to_email}, but could not move {item.json_path.name} to sent/ ({err}). "
                                "Move it there by hand before starting again, or it is sent twice") from None
        self.sent_count += 1
        today = self.sent_by_day()[now.astimezone(self.local_tz).date()]
        log.info("SENT  %s <%s>, %s, %s their time%s  [%d/%d today]", item.meta.get("to_name", ""), item.to_email,
                 place_of(item), f"{theirs:%H:%M}", " (with your newer CV)" if new_cv else "", today,
                 self.cfg.max_sends_per_day)
        if account == "iitd":  # other servers (Gmail) file their own copy in Sent
            self._file_sent_copy(msg)

    def _refresh_cv(self, item: QueuedEmail, msg) -> bool:
        """If the CV file was rebuilt after this email was queued, attach the new one."""
        path = Path(item.meta.get("cv_file") or "")
        if not item.meta.get("cv_file") or not path.is_file():
            return False
        digest = file_sha256(path)
        if not digest or digest == item.meta.get("cv_sha256"):
            return False
        name = self.cfg.cv_attachment_name
        for part in msg.iter_attachments():
            if part.get_filename() == name:
                part.set_content(path.read_bytes(), maintype="application", subtype="pdf", filename=name)
                return True
        return False

    def _failed(self, item: QueuedEmail, msg, err: SendError, now: datetime, account: str = "iitd") -> None:
        if err.kind == "auth":
            if account != "iitd":
                self._disable(account, f"{err} (check PERSONAL_SMTP_PASSWORD)")
                return
            raise SchedulerStop(f"{err}. Fix SMTP_PASSWORD (or IMAP_PASSWORD) in .env and start it again; "
                                "nothing was sent")
        if err.kind == "network":
            self.down_until[account] = now + NETWORK_RETRY
            if account not in self.warned:
                log.warning("cannot reach %s (%s). Its emails stay queued; I try again every 5 minutes, and an "
                            "email whose window closes moves to its next window.", account_label(account, self.cfg), err)
                self.warned.add(account)
            return
        if err.kind == "temporary":
            failures = int(item.meta.get("temporary_failures") or 0) + 1
            item.meta.update(temporary_failures=failures, last_error=str(err))
            if failures < MAX_TEMPORARY_FAILURES:
                item.meta["retry_after"] = (now + TEMPORARY_RETRY).isoformat(timespec="seconds")
                self.outbox.save(item)
                log.warning("could not send to %s (%s); trying again in 15 minutes", item.to_email, err)
                return
        moved = self.outbox.move(item, "failed", failed_at=now.isoformat(timespec="seconds"), error=str(err),
                                 error_kind=err.kind)
        if err.kind == "uncertain":
            log.error("email to %s may or may not have gone out (%s). Look in your Sent folder; if it is not there, "
                      "run: python3 scheduler.py --to-drafts %s", item.to_email, err, item.to_email)
            return
        if account != "iitd":  # the IITD Drafts folder is the wrong mailbox for it
            log.error("could not send to %s from the %s account (%s). The email is in %s", item.to_email, account,
                      err, moved.eml_path)
            return
        if self._save_draft(msg):
            log.error("could not send to %s (%s). Saved it in your Drafts folder to fix and send by hand.",
                      item.to_email, err)
        else:
            log.error("could not send to %s (%s). The email is in %s", item.to_email, err, moved.eml_path)

    def _imap(self) -> Mailer | None:
        if self.mailer and self.mailer.conn is None:
            self.mailer.connect()
        return self.mailer

    def _file_sent_copy(self, msg) -> None:
        if not self.cfg.save_sent_copy:
            return
        try:
            mailer = self._imap()
            if mailer and not mailer.save_sent(msg):
                log.warning("no Sent folder found, so webmail has no copy of this email (set IMAP_SENT_FOLDER)")
        except (MailboxError, imaplib.IMAP4.error, OSError) as err:
            log.warning("sent, but could not file a copy in your Sent folder: %s", err)

    def _save_draft(self, msg) -> bool:
        try:
            mailer = self._imap()
            if mailer:
                mailer.save_draft(msg)
                return True
        except (MailboxError, imaplib.IMAP4.error, OSError) as err:
            log.warning("could not save it as a draft either: %s", err)
        return False

    # ---- main loop -----------------------------------------------------------------------------------
    def start(self) -> None:
        cfg = self.cfg
        queued = self.outbox.bucket_counts()
        log.info("Scheduler started; your time zone is %s. Outbox: %s", zone_name(self.local_tz), self.outbox.root)
        log.info("%d email(s) queued%s", sum(queued.values()),
                 (": " + ", ".join(f"{b.replace('_', ' ')} {n}" for b, n in queued.most_common())) if queued else
                 "; new ones appear when run.py finishes them (SEND_MODE=schedule)")
        log.info("Limits: %d a day, about %ds apart, %d min wait after queueing; your online hours: %s",
                 cfg.max_sends_per_day, cfg.send_delay_seconds, cfg.schedule_hold_minutes,
                 hours_text(cfg.scheduler_online_hours))
        try:
            self.sender.check()
            log.info("IITD SMTP login OK")
        except SendError as err:
            if err.kind == "auth":
                raise SchedulerStop(f"{err}. Fix SMTP_PASSWORD (or IMAP_PASSWORD) in .env") from None
            log.warning("IITD SMTP not reachable right now (%s). I keep trying; emails wait for their windows.", err)
            self.down_until["iitd"] = self.now() + NETWORK_RETRY
            self.warned.add("iitd")
        others = sorted({account_of(i) for i in self.outbox.queued()} - {"iitd"})
        if cfg.personal_sender_email and cfg.personal_smtp_password and "personal" not in others:
            others.append("personal")
        for account in others:
            sender = self._sender(account)
            if sender is None:
                continue
            try:
                sender.check()
                log.info("%s login OK", account_label(account, cfg))
            except SendError as err:
                if err.kind == "auth":
                    self._disable(account, f"{err} (check PERSONAL_SMTP_PASSWORD)")
                    continue
                log.warning("%s not reachable right now (%s). I keep trying.", account_label(account, cfg), err)
                self.down_until[account] = self.now() + NETWORK_RETRY
                self.warned.add(account)

    def run(self, once: bool = False) -> int:
        lock = RunLock(self.outbox.root / "scheduler.lock")
        if not lock.acquire():
            log.error("Another scheduler is already running (process %s). Keep that one; Ctrl+C in its terminal "
                      "stops it.", lock.holder())
            return 1
        try:
            self.start()
            while True:
                wake = self.tick()
                if once and (not self.due_left or self.down_until):
                    break  # --once: nothing more due right now, or SMTP unreachable (the next run retries)
                self._sleep_until(wake)
        except SchedulerStop as err:
            log.error("Scheduler stopped: %s", err)
            return 2
        except KeyboardInterrupt:
            log.info("Scheduler stopped. Queued emails stay in %s and go out when you start it again.",
                     self.outbox.root / "queue")
        finally:
            if self.mailer:
                self.mailer.close()
            lock.release()
        if once:
            log.info("Sent %d email(s) in this pass.", self.sent_count)
        return 0

    def _sleep_until(self, wake: datetime) -> None:
        while (left := (wake - self.now()).total_seconds()) > 0:
            self.sleep(min(left, 30.0))  # short naps, so a laptop that slept catches up quickly


# ---- command line helpers ----------------------------------------------------------------------------
def setup_logging(cfg) -> None:
    root = logging.getLogger("coldmail")
    root.setLevel(logging.DEBUG)
    root.handlers.clear()
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(getattr(logging, cfg.log_level, logging.INFO))
    console.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%a %H:%M"))
    root.addHandler(console)
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(cfg.output_dir / "scheduler.log", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)


def problems(cfg) -> list[str]:
    found = []
    if not cfg.sender_email:
        found.append("SENDER_EMAIL is empty (your IITD address, used in the From line)")
    if not cfg.smtp_username:
        found.append("SMTP_USERNAME (or IMAP_USERNAME) is empty")
    try:
        load_send_times(cfg.send_times_file)
    except SendTimesError as err:
        found.append(str(err))
    try:
        timezones.zone_table()
    except timezones.TimeZoneDataError as err:
        found.append(str(err))
    return found


def show_plan(cfg, now: datetime | None = None) -> int:
    outbox = Outbox(cfg.outbox_dir)
    local_tz = timezones.local_zone()
    try:
        times = load_send_times(cfg.send_times_file)
    except SendTimesError as err:
        print(err)
        return 2
    items = outbox.queued()
    if not items:
        print(f"The outbox is empty ({outbox.root / 'queue'}). With SEND_MODE=schedule, python3 run.py fills it.")
        return 0
    now = now or datetime.now(UTC)
    sent = outbox.sent_counts(local_tz) + pipeline_sends(cfg)
    plans = make_planner(cfg, times, local_tz).plan(items, now, sent)
    buckets = outbox.bucket_counts()
    print(f"{len(items)} email(s) queued in {len(buckets)} bucket(s): "
          + ", ".join(f"{b.replace('_', ' ')} {n}" for b, n in buckets.most_common()))
    print(f"Limit {cfg.max_sends_per_day} a day ({sent[now.astimezone(local_tz).date()]} sent today), about "
          f"{cfg.send_delay_seconds}s apart. Your time zone: {zone_name(local_tz)}; online hours: "
          f"{hours_text(cfg.scheduler_online_hours)}.")
    planned = sorted((i for i in items if plans[i.id]), key=lambda i: plans[i.id].at)
    current = None
    for item in planned:
        slot = plans[item.id]
        yours = slot.at.astimezone(local_tz)
        if yours.date() != current:
            current = yours.date()
            print(f"\n{yours:%A %d %B} (your date)")
        theirs = slot.at.astimezone(zone_of(item))
        extra = "" if slot.kind == "best" else f"  ({slot.kind} window)"
        rule = own_rule(item)
        extra += f"  (own window {describe_rule(rule)})" if rule else ""
        extra += f"  from {account_of(item)}" if account_of(item) != "iitd" else ""
        print(f"  {yours:%H:%M} yours = {theirs:%H:%M} {place_of(item):<15} {item.meta.get('to_name', '')} "
              f"<{item.to_email}>{extra}")
    unplanned = [i for i in items if not plans[i.id]]
    if unplanned:
        print(f"\nNot planned (no slot in the next {HORIZON_DAYS} days; check MAX_SENDS_PER_DAY and send_times.txt):")
        for item in unplanned:
            print(f"  {place_of(item)}: {item.meta.get('to_name', '')} <{item.to_email}>")
    print("\nTake one out: python3 scheduler.py --cancel EMAIL   |   edit it in webmail first: --to-drafts EMAIL")
    return 0


def cancel(cfg, ident: str) -> int:
    outbox = Outbox(cfg.outbox_dir)
    matches = outbox.find(ident)
    if len(matches) != 1:
        print(f"No queued email matches '{ident}'." if not matches else
              f"'{ident}' matches {len(matches)} emails; use the full address.")
        return 1
    item = outbox.move(matches[0], "cancelled", cancelled_at=now_iso())
    print(f"Cancelled the email to {item.meta.get('to_name', '')} <{item.to_email}> (kept in {item.json_path.parent}).")
    print("They stay in the draftbin, so run.py will not write to them again; remove their entry from "
          f"{cfg.data_dir / 'draftbin.json'} to allow a new email.")
    return 0


def to_drafts(cfg, ident: str, password: str) -> int:
    outbox = Outbox(cfg.outbox_dir)
    matches = outbox.find(ident, states=("queue", "failed"))
    if len(matches) != 1:
        print(f"No queued or failed email matches '{ident}'." if not matches else
              f"'{ident}' matches {len(matches)} emails; use the full address.")
        return 1
    item = matches[0]
    if account_of(item) != "iitd":
        print(f"This email is written to go out from your {account_of(item)} account ({item.meta.get('from_email', '')}), "
              f"so it does not belong in your IITD Drafts folder. Take it out with --cancel {item.to_email} and send "
              f"{item.eml_path} from that account by hand.")
        return 1
    mailer = Mailer(cfg, password)
    try:
        folder = mailer.connect()
        mailer.save_draft(item.message())
    except (MailboxError, imaplib.IMAP4.error, OSError) as err:
        print(f"Could not reach your mailbox: {err}")
        return 3
    finally:
        mailer.close()
    outbox.move(item, "drafted", drafted_at=now_iso())
    print(f"The email to {item.meta.get('to_name', '')} <{item.to_email}> is now in your '{folder}' folder; "
          "the scheduler will not send it.")
    return 0
