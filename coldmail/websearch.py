"""Optional web search used to find a professor's homepage and email.

duckduckgo  free, no key; unofficial HTML endpoint, so it can rate-limit or change without notice
brave       Brave Search API key (free plan available)
tavily      Tavily API key (free monthly credits)
none        skip web search (emails then come only from paper PDFs, ORCID and affiliations)
"""

from __future__ import annotations

import html
import logging
import re
import threading
import urllib.parse

from .net import Http, HttpError, NetworkError

log = logging.getLogger("coldmail.websearch")


class WebSearch:
    def __init__(self, http: Http, provider: str, brave_key: str = "", tavily_key: str = ""):
        self.http = http
        self.provider = provider
        self.brave_key = brave_key
        self.tavily_key = tavily_key
        self._disabled = provider == "none"
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return not self._disabled

    def search(self, query: str, n: int = 6) -> list[tuple[str, str, str]]:
        """Returns (url, title, snippet) tuples."""
        if self._disabled:
            return []
        try:
            if self.provider == "brave":
                return self._brave(query, n)
            if self.provider == "tavily":
                return self._tavily(query, n)
            return self._duckduckgo(query, n)
        except (HttpError, NetworkError) as err:
            if isinstance(err, HttpError) and err.status in (401, 403, 429, 202):
                with self._lock:
                    if not self._disabled:
                        log.warning("web search (%s) stopped for this run: %s", self.provider, err)
                    self._disabled = True
            else:
                log.debug("web search failed: %s", err)
            return []

    def _duckduckgo(self, query: str, n: int):
        resp = self.http.request("POST", "https://html.duckduckgo.com/html/",
                                 data=urllib.parse.urlencode({"q": query}).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"},
                                 retries=1)
        page = resp.text()
        if "result__a" not in page:
            if "anomaly" in page.lower() or "captcha" in page.lower():
                raise HttpError(429, "duckduckgo (bot check)")
            return []
        results = []
        for match in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, flags=re.S):
            href = html.unescape(match.group(1))
            if "uddg=" in href:
                href = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).get("uddg", [""])[0])
            if href.startswith("//"):
                href = "https:" + href
            if not href.startswith("http") or "duckduckgo.com/y.js" in href:
                continue
            title = re.sub(r"<[^>]+>", "", html.unescape(match.group(2))).strip()
            results.append((href, title, ""))
            if len(results) >= n:
                break
        return results

    def _brave(self, query: str, n: int):
        data = self.http.get_json("https://api.search.brave.com/res/v1/web/search",
                                  params={"q": query, "count": n},
                                  headers={"X-Subscription-Token": self.brave_key, "Accept": "application/json"})
        return [(r.get("url", ""), r.get("title", ""), r.get("description", ""))
                for r in ((data.get("web") or {}).get("results") or [])[:n] if r.get("url")]

    def _tavily(self, query: str, n: int):
        resp = self.http.request("POST", "https://api.tavily.com/search",
                                 json_body={"query": query, "max_results": n},
                                 headers={"Authorization": f"Bearer {self.tavily_key}"})
        data = resp.json()
        return [(r.get("url", ""), r.get("title", ""), r.get("content", ""))
                for r in (data.get("results") or [])[:n] if r.get("url")]
