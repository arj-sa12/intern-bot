"""Persistent memory between runs.

data/draftbin.json  every professor a draft was saved for (never drafted again) and the paper used.
                    Delete an entry by hand if you ever want to write to that person again.
data/seen.json      papers already screened and rejected, professors with no findable email, and
                    professors whose pages ask not to be contacted. These expire after a while.

The draftbin can be shared by several bots (the Purdue SURF bot uses this one too): every write happens
under a file lock after re-reading the file, and lookups re-read it when another process changed it.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .models import PI, Paper
from .textutil import norm_name, norm_title


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age_days(iso: str) -> float:
    try:
        then = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return 1e9
    return (datetime.now(timezone.utc) - then).total_seconds() / 86400


def _atomic_write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _load(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        backup = path.with_suffix(f".broken-{int(time.time())}.json")
        path.rename(backup)
        print(f"warning: {path.name} was not valid JSON; moved it to {backup.name} and started fresh")
        return default


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


@contextlib.contextmanager
def _file_lock(path: Path):
    """Exclusive lock on a sidecar file, so two processes never write the same JSON file at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a+", encoding="utf-8") as handle:
        try:
            import fcntl
        except ImportError:  # not Linux or macOS: no protection, but nothing breaks
            yield
            return
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def pi_keys(name: str, institution: str = "", openalex_id: str | None = None, orcid: str | None = None,
            email: str | None = None) -> set[str]:
    keys = set()
    if openalex_id:
        keys.add("oa:" + openalex_id.upper())
    if orcid:
        keys.add("orcid:" + orcid)
    if email:
        keys.add("email:" + email.lower())
    if name:
        keys.add("name:" + norm_name(name) + "|" + norm_title(institution or ""))
    return keys


def paper_keys(paper: Paper) -> set[str]:
    keys = {paper.key(), "title:" + norm_title(paper.title)}
    if paper.openalex_id:
        keys.add("oa:" + paper.openalex_id)
    return keys


class Store:
    def __init__(self, data_dir: Path, draftbin_path: Path | None = None):
        self.data_dir = data_dir
        self.draftbin_path = draftbin_path or data_dir / "draftbin.json"
        self.seen_path = data_dir / "seen.json"
        self._lock = threading.Lock()
        self.draftbin = _load(self.draftbin_path, {"version": 1, "entries": []})
        self._draftbin_stamp = _stamp(self.draftbin_path)
        self.seen = _load(self.seen_path, {"version": 1, "papers": {}, "pis": {}, "state": {}})
        for key in ("papers", "pis", "state"):
            self.seen.setdefault(key, {})
        self._index()

    def _refresh(self) -> None:
        """Re-reads draftbin.json if another process (a second run, the other bot) changed it. Call with _lock held."""
        stamp = _stamp(self.draftbin_path)
        if stamp != self._draftbin_stamp:
            self.draftbin = _load(self.draftbin_path, {"version": 1, "entries": []})
            self._draftbin_stamp = stamp
            self._index()

    def _index(self) -> None:
        self._drafted_pis: set[str] = set()
        self._drafted_papers: set[str] = set()
        for entry in self.draftbin.get("entries", []):
            self._drafted_pis |= set(entry.get("pi_keys") or [])
            self._drafted_pis |= pi_keys(entry.get("prof_name", ""), entry.get("institution", ""),
                                         entry.get("openalex_author_id"), entry.get("orcid"), entry.get("prof_email"))
            self._drafted_papers |= set(entry.get("paper_keys") or [])

    # ---- draftbin -------------------------------------------------------------------------
    def pi_drafted(self, pi: PI, email: str | None = None) -> bool:
        keys = pi_keys(pi.name, pi.institution.name, pi.openalex_id, pi.orcid, email)
        with self._lock:
            self._refresh()
            return bool(keys & self._drafted_pis)

    def paper_drafted(self, paper: Paper) -> bool:
        with self._lock:
            self._refresh()
            return bool(paper_keys(paper) & self._drafted_papers)

    def add_draft(self, entry: dict, pi: PI, paper: Paper, email: str) -> None:
        keys = pi_keys(pi.name, pi.institution.name, pi.openalex_id, pi.orcid, email)
        pkeys = paper_keys(paper)
        entry = dict(entry, pi_keys=sorted(keys), paper_keys=sorted(pkeys), drafted_at=_now_iso())
        with self._lock, _file_lock(self.draftbin_path):
            self._refresh()  # keep the entries other processes added since we last read the file
            self.draftbin.setdefault("entries", []).append(entry)
            self._drafted_pis |= keys
            self._drafted_papers |= pkeys
            _atomic_write(self.draftbin_path, self.draftbin)
            self._draftbin_stamp = _stamp(self.draftbin_path)

    def entries(self) -> list[dict]:
        with self._lock:
            self._refresh()
            return list(self.draftbin.get("entries", []))

    # ---- seen cache ----------------------------------------------------------------------
    def paper_recently_rejected(self, paper: Paper, ttl_days: int) -> bool:
        with self._lock:
            for key in paper_keys(paper):
                rec = self.seen["papers"].get(key)
                if rec and _age_days(rec.get("at", "")) < ttl_days:
                    return True
        return False

    def reject_paper(self, paper: Paper, reason: str) -> None:
        with self._lock:
            self.seen["papers"][paper.key()] = {"at": _now_iso(), "reason": reason[:200], "title": paper.title[:160]}

    def pi_blocked(self, pi: PI, no_email_days: int) -> bool:
        with self._lock:
            for key in pi_keys(pi.name, pi.institution.name, pi.openalex_id, pi.orcid):
                rec = self.seen["pis"].get(key)
                if not rec:
                    continue
                limit = 3650 if rec.get("reason") == "do_not_contact" else no_email_days
                if _age_days(rec.get("at", "")) < limit:
                    return True
        return False

    def block_pi(self, pi: PI, reason: str) -> None:
        key = sorted(pi_keys(pi.name, pi.institution.name, pi.openalex_id, pi.orcid))[0]
        with self._lock:
            self.seen["pis"][key] = {"at": _now_iso(), "reason": reason, "name": pi.name, "institution": pi.institution.name}

    def get_state(self, key: str, default=None):
        with self._lock:
            return self.seen["state"].get(key, default)

    def set_state(self, key: str, value) -> None:
        with self._lock:
            self.seen["state"][key] = value

    def save(self) -> None:
        with self._lock:
            _atomic_write(self.seen_path, self.seen)
