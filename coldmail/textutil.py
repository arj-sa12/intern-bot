"""Text helpers: normalisation, HTML to text, abstract reconstruction, simple keyword overlap."""

from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "based", "be", "by", "for", "from", "in", "into", "is", "it",
    "its", "of", "on", "or", "our", "that", "the", "their", "this", "to", "using", "via", "we", "with",
    "toward", "towards", "new", "novel", "approach", "method", "methods", "study",
}


def ascii_fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()


def norm_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def clean_person_name(text: str) -> str:
    """Unicode hyphens and odd spaces (common in OpenAlex names) to plain ASCII ones."""
    text = re.sub(r"[‐‑‒–—−]", "-", text or "")
    return norm_space(text.replace(" ", " "))


def norm_title(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", ascii_fold(text).lower()).strip()


def norm_name(text: str) -> str:
    return re.sub(r"[^a-z]+", " ", ascii_fold(text).lower()).strip()


def strip_tags(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return norm_space(html.unescape(text))


def abstract_from_inverted(index: dict | None) -> str:
    if not index:
        return ""
    slots: dict[int, str] = {}
    for word, positions in index.items():
        for pos in positions:
            slots[pos] = word
    return norm_space(" ".join(slots[i] for i in sorted(slots)))


def keywords(text: str) -> set[str]:
    tokens = re.findall(r"[a-z][a-z0-9-]+", ascii_fold(text).lower())
    return {t for t in tokens if t not in STOPWORDS and len(t) > 2}


def keyword_overlap(query: str, text: str) -> float:
    q = keywords(query)
    if not q:
        return 0.0
    t = keywords(text)
    return len(q & t) / len(q)


def word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'.-]*", text or ""))


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.?!])\s+(?=[A-Z0-9\"'(])", norm_space(text))
    return [p for p in parts if p]


def normalise_for_match(text: str) -> str:
    text = ascii_fold(text).lower()
    text = re.sub(r"[‐-―-]", " ", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "td", "dd", "dt"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "a":
            for key, value in attrs:
                if key == "href" and value:
                    self.links.append(value.strip())
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self._skip:
            self.parts.append(data)


def html_to_text(raw_html: str, max_chars: int | None = None) -> tuple[str, list[str], str]:
    """Returns (visible text, href links, page title)."""
    parser = _TextExtractor()
    try:
        parser.feed(raw_html or "")
        parser.close()
    except Exception:  # malformed HTML: keep whatever was parsed
        pass
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    if max_chars:
        text = text[:max_chars]
    return text, parser.links, norm_space(parser.title)
