"""Convert a bounded HTML/plain response to untrusted text, without a browser."""

import codecs
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

from infrastructure.url_intake import normalize_url

from . import PageError

MAX_TEXT = 16_000
_TOPICS = (
    re.compile(
        r"\b(?:prices?|pricing|rates?|tariffs?|preise?|preisliste|tarife?|цены|тарифы|прайс)\b"
    ),
    re.compile(
        r"\b(?:terms|conditions|agb|konditionen|buchungsbedingungen|условия|правила)\b"
    ),
    re.compile(
        r"\b(?:faqs?|frequently asked questions|häufige fragen|частые вопросы|вопросы и ответы)\b"
    ),
)
_META = re.compile(
    rb"""<meta\b[^>]*?\bcharset\s*=\s*['"]?\s*([\w.-]+)""", re.IGNORECASE
)
_HIDDEN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE)
_IGNORE = {
    "script",
    "style",
    "noscript",
    "svg",
    "iframe",
    "template",
    "canvas",
    "object",
}
_BREAKS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "div",
    "dl",
    "dt",
    "dd",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "footer",
    "li",
    "main",
    "nav",
    "p",
    "pre",
    "section",
    "table",
    "tr",
    "td",
    "th",
    "ul",
    "ol",
}
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}


class _HTML(HTMLParser):
    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url
        self.base = url
        self.related: dict[int, str] = {}
        self.href = None
        self.label: list[str] = []
        self.title = []
        self.body = []
        self.in_title = False
        self.skip = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if tag == self.skip:
                self.depth += 1
            return
        if tag in _BREAKS or tag in {"br", "hr"}:
            self.body.append("\n")
        if tag == "base" and (base := dict(attrs).get("href")):
            self.base = urljoin(self.url, base)
        if tag in _VOID:
            return
        attr = dict(attrs)
        if (
            tag in _IGNORE
            or "hidden" in attr
            or (attr.get("aria-hidden") or "").lower() == "true"
            or _HIDDEN.search(attr.get("style") or "")
        ):
            self.skip = tag
            self.depth = 1
        elif tag == "title":
            self.in_title = True
        elif tag == "a":
            self.href = attr.get("href")
            self.label = [attr.get("aria-label") or ""]

    def _record_link(self, href: str) -> None:
        if len(self.related) == len(_TOPICS) or href.startswith("#"):
            return
        try:
            target = normalize_url(urljoin(self.base, href))
        except ValueError:
            return
        parts, source = urlsplit(target), urlsplit(self.url)
        path = unquote(parts.path).casefold().rstrip("/")
        if (
            parts.netloc != source.netloc
            or parts.query
            or not path
            or parts.path.rstrip("/") == source.path.rstrip("/")
            or re.search(
                r"\.(?!html?$|php$)[^/]+$|/(?:logout|login|cart|checkout|admin|account|delete)(?:/|$)",
                path,
            )
        ):
            return
        label = " ".join("".join(self.label).casefold().split())
        slug = path.rsplit("/", 1)[-1].replace("_", " ")
        for index, pattern in enumerate(_TOPICS):
            if pattern.search(slug) or pattern.fullmatch(label):
                self.related.setdefault(index, target)
                return

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.depth -= 1
                if self.depth == 0:
                    self.skip = None
        elif tag == "a" and self.href:
            self._record_link(self.href)
            self.href = None
        elif tag == "title":
            self.in_title = False
        elif tag in _BREAKS:
            self.body.append("\n")

    def handle_data(self, data):
        if not self.skip:
            if self.href:
                self.label.append(data)
            target = self.title if self.in_title else self.body
            target.append(re.sub(r"\s+", " ", data))


def _decode(raw: bytes, html: bool, charset: str | None) -> str:
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", "replace")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", "replace")
    if html and not charset and (match := _META.search(raw[:2048])):
        charset = match[1].decode("ascii")
    if not charset:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp1252", "replace")
    # Do not let remote input select arbitrary Python transforms as codecs.
    try:
        name = codecs.lookup(charset).name
    except LookupError:
        raise PageError("unsupported_charset") from None
    if not re.fullmatch(
        r"utf-8(-sig)?|ascii|cp125[0-8]|iso8859-\d+|koi8-[ru]|"
        r"gbk|gb18030|big5|shift_jis|euc_jp|euc_kr",
        name,
    ):
        raise PageError("unsupported_charset")
    return raw.decode(name, "replace")


def extract(raw: bytes, content_type: str, charset: str | None, url: str) -> dict:
    html = content_type in {"text/html", "application/xhtml+xml"}
    text = _decode(raw, html, charset)
    if "\x00" in text:
        raise PageError("binary_content")
    result = {}
    if html:
        parser = _HTML(url)
        parser.feed(text)
        parser.close()
        text = "".join(parser.body)
        if parser.title and text.strip():
            text = "".join(parser.title) + "\n" + text
        if parser.related:
            result["related_urls"] = list(dict.fromkeys(parser.related.values()))
    lines = (" ".join(line.split()) for line in text.splitlines())
    clean = "\n".join(line for line in lines if line)
    if not clean:
        raise PageError("empty_content")
    result["text"] = clean[: MAX_TEXT - 1] + "…" if len(clean) > MAX_TEXT else clean
    return result
