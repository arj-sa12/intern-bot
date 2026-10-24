"""Mailer: builds the MIME message, then either saves it to your IITD Drafts folder (IMAP) or, in
send mode, sends it over IITD SMTP and files a copy in your Sent folder.

Draft mode never sends anything: you open IITD webmail, review each draft and press send yourself.
"""

from __future__ import annotations

import imaplib
import logging
import random
import re
import smtplib
import ssl
import threading
import time
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

log = logging.getLogger("coldmail.mailer")

DRAFT_NAMES = ("drafts", "inbox.drafts", "inbox/drafts", "draft", "brouillons", "entwurfe", "entwürfe")
SENT_NAMES = ("sent", "sent items", "sent messages", "sent mail", "inbox.sent", "inbox/sent", "inbox.sent items",
              "gesendet", "envoyés")
LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"[^"]*"|NIL)\s+(?P<name>.+)$')


class MailboxError(Exception):
    pass


class SendError(Exception):
    """kind: auth (login refused, so every send fails), network (server not reachable, try later),
    recipient (address refused), rejected (5xx for this message), temporary (4xx), or uncertain
    (connection lost mid-send, so the email may have gone out)."""

    def __init__(self, message: str, fatal: bool = False, kind: str = ""):
        super().__init__(message)
        self.kind = kind or ("auth" if fatal else "temporary")
        self.fatal = self.kind == "auth"  # True when every later send would fail too


def parse_list_line(line) -> tuple[str, str] | None:
    """(flags, raw mailbox name as the server wants it back) from one IMAP LIST response line."""
    if isinstance(line, tuple):  # literal form: (b'(\\HasNoChildren) "/" {6}', b'Drafts')
        head = line[0].decode(errors="replace")
        name = line[1].decode(errors="replace")
        match = LIST_RE.match(head.rsplit("{", 1)[0].strip() + " x")
        return (match.group("flags"), name) if match else None
    text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
    match = LIST_RE.match(text.strip())
    if not match:
        return None
    name = match.group("name").strip()
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return match.group("flags"), name


def _find_folder(lines, flag: str, names: tuple[str, ...]) -> str | None:
    parsed = [p for p in (parse_list_line(ln) for ln in lines or []) if p]
    for flags, name in parsed:
        if flag in flags.lower():
            return name
    for wanted in names:
        for _flags, name in parsed:
            if name.lower() == wanted:
                return name
    return None


def find_drafts_folder(lines) -> str | None:
    return _find_folder(lines, "\\drafts", DRAFT_NAMES)


def find_sent_folder(lines) -> str | None:
    return _find_folder(lines, "\\sent", SENT_NAMES)


def quote_mailbox(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_message(*, sender_name: str, sender_email: str, to_name: str, to_email: str, subject: str,
                  body: str, attachment: Path | None, attachment_name: str) -> EmailMessage:
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = formataddr((sender_name, sender_email)) if sender_email else sender_name
    msg["To"] = formataddr((to_name, to_email))
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    domain = sender_email.split("@", 1)[1] if "@" in sender_email else "localhost"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(body, charset="utf-8")
    if attachment and attachment.exists():
        msg.add_attachment(attachment.read_bytes(), maintype="application", subtype="pdf", filename=attachment_name)
    return msg


class Mailer:
    """IMAP side: Drafts folder (draft mode, and fallback in send mode) and Sent folder copies."""

    def __init__(self, cfg, password: str, need_sent: bool = False):
        self.cfg = cfg
        self.password = password
        self.need_sent = need_sent
        self.conn: imaplib.IMAP4_SSL | None = None
        self.folder = cfg.imap_drafts_folder or None
        self.sent_folder = cfg.imap_sent_folder or None
        self._lock = threading.Lock()

    def connect(self) -> str:
        ctx = ssl.create_default_context(cafile=self.cfg.imap_ca_file or None)
        try:
            conn = imaplib.IMAP4_SSL(self.cfg.imap_host, self.cfg.imap_port, ssl_context=ctx, timeout=30)
            conn.login(self.cfg.imap_username, self.password)
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as err:
            raise MailboxError(f"IMAP login to {self.cfg.imap_host} failed: {err}. "
                               "Are you on the IITD network or VPN, and are IMAP_USERNAME/password right?") from None
        if not self.folder or (self.need_sent and not self.sent_folder):
            typ, lines = conn.list()
            lines = lines if typ == "OK" else []
            names = [p[1] for p in (parse_list_line(x) for x in lines or []) if p]
            self.folder = self.folder or find_drafts_folder(lines)
            if not self.folder:
                conn.logout()
                raise MailboxError("no Drafts folder found; set IMAP_DRAFTS_FOLDER in .env to one of: " + ", ".join(names[:30]))
            if self.need_sent:
                self.sent_folder = self.sent_folder or find_sent_folder(lines)
                if not self.sent_folder:
                    log.warning("[mailer] no Sent folder found, so sent emails get no copy there "
                                "(set IMAP_SENT_FOLDER to one of: %s)", ", ".join(names[:30]))
        typ, _ = conn.select(quote_mailbox(self.folder), readonly=True)
        if typ != "OK":
            raise MailboxError(f"cannot open folder '{self.folder}'")
        self.conn = conn
        return self.folder

    def _append(self, folder: str, flags: str, msg: EmailMessage) -> None:
        data = msg.as_bytes(policy=policy.SMTP)
        with self._lock:
            for attempt in range(2):
                try:
                    if self.conn is None:
                        self.connect()
                    typ, resp = self.conn.append(quote_mailbox(folder), flags,
                                                 imaplib.Time2Internaldate(time.time()), data)
                    if typ != "OK":
                        raise MailboxError(f"server refused the message for '{folder}': {resp}")
                    return
                except (imaplib.IMAP4.abort, OSError, ssl.SSLError):
                    self.conn = None  # connection dropped; reconnect once
                    if attempt:
                        raise

    def save_draft(self, msg: EmailMessage) -> None:
        self._append(self.folder, r"(\Draft \Seen)", msg)

    def save_sent(self, msg: EmailMessage) -> bool:
        if not self.sent_folder:
            return False
        self._append(self.sent_folder, r"(\Seen)", msg)
        return True

    def close(self) -> None:
        with self._lock:
            if self.conn is not None:
                try:
                    self.conn.logout()
                except (imaplib.IMAP4.error, OSError):
                    pass
                self.conn = None


class Sender:
    """SMTP side (send mode and the scheduler). Sends one message at a time; with pace=True it also
    keeps a randomised gap between sends (the scheduler keeps its own gap instead)."""

    def __init__(self, cfg, password: str, pace: bool = True):
        self.cfg = cfg
        self.password = password
        self.pace = pace
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def _connect(self) -> smtplib.SMTP:
        ctx = ssl.create_default_context(cafile=self.cfg.imap_ca_file or None)
        try:
            if self.cfg.smtp_security == "ssl":
                smtp = smtplib.SMTP_SSL(self.cfg.smtp_host, self.cfg.smtp_port, context=ctx, timeout=30)
            else:
                smtp = smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=30)
                smtp.ehlo()
                smtp.starttls(context=ctx)
                smtp.ehlo()
        except (OSError, smtplib.SMTPException, ssl.SSLError) as err:
            raise SendError(f"cannot connect to {self.cfg.smtp_host}:{self.cfg.smtp_port}: {err}. "
                            "Are you on the IITD network or VPN?", kind="network") from None
        try:
            smtp.login(self.cfg.smtp_username, self.password)
        except smtplib.SMTPAuthenticationError as err:
            smtp.close()
            raise SendError(f"SMTP login refused for {self.cfg.smtp_username}: {err}", kind="auth") from None
        except (OSError, smtplib.SMTPException) as err:
            smtp.close()
            raise SendError(f"SMTP login failed: {err}", kind="network") from None
        return smtp

    def check(self) -> None:
        smtp = self._connect()
        try:
            smtp.quit()
        except (OSError, smtplib.SMTPException):
            pass

    def send(self, msg: EmailMessage, to_email: str) -> None:
        with self._lock:
            wait = self._next_allowed - time.monotonic()
            if self.pace and wait > 0:
                log.info("[sender] waiting %.0fs before the next send", wait)
                time.sleep(wait)
            smtp = self._connect()
            try:
                smtp.send_message(msg, from_addr=self.cfg.sender_email, to_addrs=[to_email])
            except smtplib.SMTPRecipientsRefused as err:
                raise SendError(f"server refused the address {to_email}: {err}", kind="recipient") from None
            except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as err:
                code = getattr(err, "smtp_code", 0) or 0
                raise SendError(f"server did not accept the message ({code}): {err}",
                                kind="rejected" if code >= 500 else "temporary") from None
            except (smtplib.SMTPServerDisconnected, OSError) as err:
                raise SendError(f"connection lost while sending, so it may or may not have gone out: {err}",
                                kind="uncertain") from None
            except smtplib.SMTPException as err:
                raise SendError(f"sending failed: {err}") from None
            finally:
                try:
                    smtp.quit()
                except (OSError, smtplib.SMTPException):
                    pass
            gap = self.cfg.send_delay_seconds * random.uniform(0.6, 1.4)
            self._next_allowed = time.monotonic() + gap
