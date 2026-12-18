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
_TRUNCATION = "\n[GeoLab: page text truncated]"
_META = re.compile(
    rb"""<meta\b[^>]*?\bcharset\s*=\s*['"]?\s*([\w.-]+)""", re.IGNORECASE
)
_HIDDEN = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE)
_EDITS = {
    "del": "deleted",
    "s": "struck out",
    "strike": "struck out",
    "ins": "inserted",
}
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
    "caption",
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


class _Table:
    """Write rows in place, keeping nested tables inside their parent cell."""

    def __init__(self, nested: bool):
        self.nested = nested
        self.columns = 0
        self.cell_start = None

    def end_cell(self, output, text_count):
        if self.cell_start == text_count:
            output.append("—")
        self.cell_start = None

    def end_row(self, output, text_count):
        self.end_cell(output, text_count)
        if self.columns:
            output.append("] " if self.nested else "\n")
        self.columns = 0

    def start_cell(self, output, text_count, attrs):
        # Closing tags for td, th and tr are optional in HTML.
        self.end_cell(output, text_count)
        if self.columns:
            output.append(" ¦ " if self.nested else " | ")
        else:
            output.append(" [" if self.nested else "\n")
        self.columns += 1
        self.cell_start = text_count
        # Record merged cells without multiplying output by untrusted spans.
        for key in ("rowspan", "colspan"):
            span = attrs.get(key) or ""
            if span != "1" and re.fullmatch(r"[0-9]{1,5}", span):
                output.append(f"[{key}={span}] ")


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
        self.skipped = []
        self.tables = []
        self.edits = []
        # Formatting alone must not count as evidence in a cell or on a page.
        self.text_count = 0

    def _break(self):
        if self.tables and (len(self.tables) > 1 or self.tables[-1].columns):
            self.body.append(" ")
        else:
            self.body.append("\n")

    def _skipping(self, tag, *, closing=False):
        if not self.skipped:
            return False
        hidden = self.skipped[-1]
        if closing and tag == hidden:
            self.skipped.pop()
        elif hidden in {"td", "th", "tr"} and (
            tag in {"tr", "tbody", "thead", "tfoot"}
            or (closing and tag == "table")
            or (not closing and hidden != "tr" and tag in {"td", "th"})
        ):
            # An omitted closing tag must not hide the rest of the page.
            self.skipped.pop()
            return False
        elif not closing and (tag == hidden or tag == "table" or tag in _IGNORE):
            # Cells inside a nested table or template cannot end a hidden cell.
            self.skipped.append(tag)
        return True

    def handle_starttag(self, tag, attrs):
        if self._skipping(tag):
            return
        attr = dict(attrs)
        if tag == "base" and attr.get("href"):
            self.base = urljoin(self.url, attr["href"])
        # A hidden cell still occupies its column. Hide all its descendants.
        is_cell = bool(self.tables) and tag in {"td", "th"}
        if is_cell:
            self.tables[-1].start_cell(self.body, self.text_count, attr)
        if (
            tag in _IGNORE
            or "hidden" in attr
            or (attr.get("aria-hidden") or "").strip().lower() == "true"
            or _HIDDEN.search(attr.get("style") or "")
        ):
            if tag not in _VOID:
                self.skipped.append(tag)
            return
        if is_cell:
            return
        if tag == "table":
            self._break()
            self.tables.append(_Table(nested=bool(self.tables)))
        elif self.tables and tag == "tr":
            self.tables[-1].end_row(self.body, self.text_count)
        elif tag in _EDITS:
            self.edits.append((tag, len(self.body), self.text_count))
            self.body.append(f" [{_EDITS[tag]}: ")
        elif tag == "title":
            self.in_title = True
        elif tag == "a":
            self.href = attr.get("href")
            self.label = [attr.get("aria-label") or ""]

        elif tag in _BREAKS or tag in {"br", "hr"}:
            self._break()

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
        if self._skipping(tag, closing=True):
            return
        if tag == "a" and self.href:
            self._record_link(self.href)
            self.href = None
        elif tag == "title":
            self.in_title = False
        elif self.tables and tag == "table":
            self.tables.pop().end_row(self.body, self.text_count)
            self._break()
        elif self.tables and tag == "tr":
            self.tables[-1].end_row(self.body, self.text_count)
        elif self.tables and tag in {"th", "td"}:
            self.tables[-1].end_cell(self.body, self.text_count)
        elif self.edits and tag == self.edits[-1][0]:
            _, start, before = self.edits.pop()
            if self.text_count == before:
                self.body[start] = ""
            else:
                self.body.append("] ")
        elif tag in _BREAKS:
            self._break()

    def handle_data(self, data):
        if self.skipped:
            return
        if self.href:
            self.label.append(data)
        value = re.sub(r"\s+", " ", data)
        if self.in_title:
            self.title.append(value)
            return
        if value.strip():
            self.text_count += 1
        if self.tables:
            value = value.replace("|", r"\|").replace("¦", r"\¦")
        self.body.append(value)

    def close(self):
        super().close()
        while self.tables:
            self.tables.pop().end_row(self.body, self.text_count)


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
        if not parser.text_count:
            raise PageError("empty_content")
        text = "".join(parser.body)
        if parser.title:
            text = "".join(parser.title) + "\n" + text
        if parser.related:
            result["related_urls"] = list(dict.fromkeys(parser.related.values()))
    lines = (" ".join(line.split()) for line in text.splitlines())
    clean = "\n".join(line for line in lines if line)
    if not clean:
        raise PageError("empty_content")
    if len(clean) > MAX_TEXT:
        clean = clean[: MAX_TEXT - len(_TRUNCATION)] + _TRUNCATION
        result["truncated"] = True
    result["text"] = clean
    return result
