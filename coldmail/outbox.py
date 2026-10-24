"""Outbox: finished emails waiting for the scheduler, one bucket (folder) per country.

data/outbox/queue/<country>/<id>.eml    the complete email with the CV attached (open it to read it)
data/outbox/queue/<country>/<id>.json   who it goes to, their time zone and priority
(The other bots queue into data/outbox/queue/purdue_surf/, queue/target_institutes/ and queue/tiip/.)
Once handled, both files move to sent/, failed/, cancelled/ or drafted/ (same bucket names).

The pipeline only adds files and the scheduler only moves them, so the two can run at the same time.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone, tzinfo
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

STATES = ("queue", "sent", "failed", "cancelled", "drafted")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_time(text) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def bucket_name(country: str) -> str:
    slug = "".join(ch if ch.isalnum() else "_" for ch in (country or "").lower()).strip("_")
    return slug or "unknown"


def file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _dump(meta: dict) -> bytes:
    return json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8")


@dataclass
class QueuedEmail:
    meta: dict
    json_path: Path

    @property
    def eml_path(self) -> Path:
        return self.json_path.with_suffix(".eml")

    @property
    def id(self) -> str:
        return str(self.meta.get("id") or self.json_path.stem)

    @property
    def bucket(self) -> str:
        return self.json_path.parent.name

    @property
    def state(self) -> str:
        return self.json_path.parent.parent.name

    @property
    def to_email(self) -> str:
        return str(self.meta.get("to_email") or "")

    @property
    def country_code(self) -> str:
        return str(self.meta.get("country_code") or "").upper()

    @property
    def timezone(self) -> str:
        return str(self.meta.get("timezone") or "")

    @property
    def priority(self) -> float:
        try:
            return float(self.meta.get("priority") or 0)
        except (TypeError, ValueError):
            return 0.0

    @property
    def created_at(self) -> datetime:
        return parse_time(self.meta.get("created_at")) or EPOCH

    @property
    def retry_after(self) -> datetime | None:
        return parse_time(self.meta.get("retry_after"))

    def message(self) -> EmailMessage:
        with open(self.eml_path, "rb") as fh:
            return BytesParser(policy=policy.SMTP).parse(fh)


class Outbox:
    def __init__(self, root: Path):
        self.root = root

    def add(self, msg: EmailMessage, meta: dict) -> QueuedEmail:
        # a bot may name its own bucket (the Purdue SURF bot uses purdue_surf); otherwise one per country
        bucket = bucket_name(meta.get("bucket") or meta.get("country") or meta.get("country_code") or "")
        folder = self.root / "queue" / bucket
        folder.mkdir(parents=True, exist_ok=True)
        meta = dict(meta, status="queued", bucket=bucket, created_at=meta.get("created_at") or now_iso())
        json_path = folder / f"{meta['id']}.json"
        _write_atomic(json_path.with_suffix(".eml"), msg.as_bytes(policy=policy.SMTP))
        _write_atomic(json_path, _dump(meta))  # written last: the scheduler only sees complete emails
        return QueuedEmail(meta, json_path)

    def items(self, state: str = "queue") -> list[QueuedEmail]:
        found = []
        for path in sorted((self.root / state).glob("*/*.json")):
            try:
                meta = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            item = QueuedEmail(meta, path)
            if state == "queue" and not item.eml_path.exists():
                continue
            found.append(item)
        return found

    def queued(self) -> list[QueuedEmail]:
        return self.items("queue")

    def still_queued(self, item: QueuedEmail) -> bool:
        return item.state == "queue" and item.json_path.exists() and item.eml_path.exists()

    def save(self, item: QueuedEmail) -> bool:
        """Rewrites an item's details where it is; False if it was moved or deleted meanwhile."""
        if not item.json_path.exists():
            return False
        _write_atomic(item.json_path, _dump(item.meta))
        return True

    def move(self, item: QueuedEmail, state: str, **fields) -> QueuedEmail:
        if state not in STATES:
            raise ValueError(f"unknown outbox state {state}")
        target = self.root / state / item.bucket
        target.mkdir(parents=True, exist_ok=True)
        old_eml = item.eml_path
        new_json = target / item.json_path.name
        os.replace(item.json_path, new_json)  # first, so it can never be picked up from the queue again
        moved = QueuedEmail(dict(item.meta, status=state, **fields), new_json)
        _write_atomic(new_json, _dump(moved.meta))
        if old_eml.exists() and old_eml != moved.eml_path:
            os.replace(old_eml, moved.eml_path)
        return moved

    def find(self, ident: str, states: tuple[str, ...] = ("queue",)) -> list[QueuedEmail]:
        """Items whose id starts with `ident`, or whose address is `ident`."""
        ident = ident.strip().lower()
        matches = []
        for state in states:
            for item in self.items(state):
                if item.id.lower() == ident or item.to_email.lower() == ident:
                    return [item]
                if ident and item.id.lower().startswith(ident):
                    matches.append(item)
        return matches

    def sent_counts(self, tz: tzinfo) -> Counter:
        """Emails sent by the scheduler per day, in your own time zone."""
        counts: Counter = Counter()
        for item in self.items("sent"):
            when = parse_time(item.meta.get("sent_at"))
            if when:
                counts[when.astimezone(tz).date()] += 1
        return counts

    def sent_on(self, day: date, tz: tzinfo) -> int:
        return self.sent_counts(tz).get(day, 0)

    def status_by_message_id(self) -> dict[str, str]:
        status = {}
        for state in STATES:
            for item in self.items(state):
                if item.meta.get("message_id"):
                    status[item.meta["message_id"]] = state
        return status

    def bucket_counts(self) -> Counter:
        return Counter(item.bucket for item in self.queued())
