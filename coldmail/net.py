"""Small HTTP client on urllib: per-host rate limits, retries with backoff, gzip and size caps.

Every API in this project is polite-use only, so each host gets a minimum gap between requests
no matter how many worker threads are running.
"""

from __future__ import annotations

import gzip
import http.client
import json
import logging
import random
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

log = logging.getLogger("coldmail.net")

HOST_INTERVALS = {
    "api.openalex.org": 0.12,
    "api.semanticscholar.org": 1.1,
    "export.arxiv.org": 3.1,
    "arxiv.org": 3.1,
    "www.ebi.ac.uk": 0.15,
    "api.crossref.org": 0.1,
    "pub.orcid.org": 0.15,
    "html.duckduckgo.com": 2.5,
    "api.search.brave.com": 1.1,
    "api.tavily.com": 0.5,
}
DEFAULT_INTERVAL = 0.5
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRY_WAIT = 90


class NetworkError(Exception):
    pass


class TooLarge(NetworkError):
    pass


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: bytes = b"", headers: dict | None = None):
        self.status = status
        self.url = url
        self.body = body
        self.headers = headers or {}
        super().__init__(f"HTTP {status} from {_short(url)}")

    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes
    url: str

    def text(self) -> str:
        ctype = self.headers.get("content-type", "")
        charset = "utf-8"
        if "charset=" in ctype:
            charset = ctype.split("charset=", 1)[1].split(";")[0].strip().strip('"') or "utf-8"
        try:
            return self.body.decode(charset, "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.body.decode("utf-8-sig"))


def _short(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.netloc}{parts.path}"[:120]


def _retry_after(headers: dict) -> float | None:
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


def _decompress(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    try:
        if "gzip" in encoding:
            return gzip.decompress(raw)
        if "deflate" in encoding:
            return zlib.decompress(raw)
    except (OSError, zlib.error):
        return raw
    return raw


class Http:
    def __init__(self, user_agent: str, timeout: int = 30):
        self.user_agent = user_agent
        self.timeout = timeout
        self.ctx = ssl.create_default_context()
        self._next_slot: dict[str, float] = {}
        self._lock = threading.Lock()

    def _wait_turn(self, host: str) -> None:
        interval = HOST_INTERVALS.get(host, DEFAULT_INTERVAL)
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(host, 0.0))
            self._next_slot[host] = slot + interval
        if slot > now:
            time.sleep(slot - now)

    def request(self, method: str, url: str, *, params: dict | None = None, headers: dict | None = None,
                data: bytes | None = None, json_body=None, timeout: float | None = None, retries: int = 3,
                max_bytes: int = 20_000_000, allow_status=()) -> Response:
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(clean, doseq=True)
        hdrs = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip", "Accept": "*/*"}
        if headers:
            hdrs.update(headers)
        body = data
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        host = urllib.parse.urlsplit(url).hostname or ""
        attempt = 0
        while True:
            self._wait_turn(host)
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout, context=self.ctx) as resp:
                    status = resp.status
                    rh = {k.lower(): v for k, v in resp.headers.items()}
                    raw = resp.read(max_bytes + 1)
                    final_url = resp.geturl()
                if len(raw) > max_bytes:
                    raise TooLarge(f"response larger than {max_bytes} bytes from {_short(url)}")
            except urllib.error.HTTPError as e:
                status = e.code
                rh = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
                try:
                    raw = e.read(2_000_000)
                except (OSError, http.client.HTTPException):
                    raw = b""
                final_url = url
            except TooLarge:
                raise
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError,
                    http.client.HTTPException, OSError) as e:
                if attempt < retries:
                    attempt += 1
                    time.sleep(min(30.0, 1.5 * 2 ** attempt + random.random()))
                    continue
                raise NetworkError(f"{type(e).__name__}: {e} ({_short(url)})") from e
            raw = _decompress(raw, rh.get("content-encoding", ""))
            if status in RETRY_STATUSES and attempt < retries:
                delay = _retry_after(rh)
                if delay is None:
                    delay = min(30.0, 1.5 * 2 ** attempt + random.random())
                if delay <= MAX_RETRY_WAIT:
                    attempt += 1
                    log.debug("HTTP %s from %s, retrying in %.1fs", status, _short(url), delay)
                    time.sleep(delay)
                    continue
            if 200 <= status < 300 or status in allow_status:
                return Response(status, rh, raw, final_url)
            raise HttpError(status, url, raw, rh)

    def get_json(self, url: str, **kw):
        return self.request("GET", url, **kw).json()

    def get_text(self, url: str, **kw) -> str:
        return self.request("GET", url, **kw).text()
