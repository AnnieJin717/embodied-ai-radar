"""Bounded historical discovery using the official 36Kr sitemap."""
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .news_36kr import FetchError, TOPICS, canonical_url, check_robots, http_get, publication_date

SITEMAP = "https://www.36kr.com/sitemap.xml"
BEIJING = timezone(timedelta(hours=8))
MAX_INDEXES = 3
MAX_ARTICLES = 16


def day_of(value):
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        moment = datetime.fromisoformat(value)
        return moment.replace(tzinfo=moment.tzinfo or BEIJING).astimezone(BEIJING).date()
    except ValueError:
        return None


def sitemap_rows(raw):
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)\b", raw, re.I):
        raise FetchError("Unsupported 36Kr sitemap XML.")
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise FetchError("36Kr sitemap did not return valid XML.") from exc
    kind = root.tag.rsplit("}", 1)[-1]
    if kind not in {"urlset", "sitemapindex"}:
        raise FetchError("Unexpected 36Kr sitemap format.")
    return kind, [(
        row.findtext("{*}loc"), row.findtext("{*}lastmod"),
        row.findtext("{*}news/{*}publication_date"), row.findtext("{*}news/{*}title"),
    ) for row in root]


class Metadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            attributes = dict(attrs)
            key = attributes.get("property") or attributes.get("name") or attributes.get("itemprop")
            if key and attributes.get("content"):
                self.fields.setdefault(key.lower(), attributes["content"])


def article_row(url, raw, target):
    parser = Metadata()
    parser.feed(raw.decode("utf-8", errors="replace"))
    metadata = parser.fields
    published = next((metadata[key] for key in ("article:published_time", "datepublished", "pubdate", "publishdate")
                      if key in metadata), None)
    title = metadata.get("og:title") or metadata.get("twitter:title")
    description = metadata.get("og:description") or metadata.get("description", "")
    return make_row(url, title, description, published, target)


def make_row(url, title, description, published, target):
    if not title or day_of(published) != target:
        return None
    labels = [word for word in TOPICS if word in (title + " " + description).casefold()]
    if not labels:
        return None
    when = publication_date(published) or datetime.fromisoformat(published).replace(tzinfo=BEIJING).isoformat()
    return {"url": url, "title": title, "published_at": when, "source": "36Kr",
            "keywords": labels, "topic_focus": "primary" if any(word in title.casefold() for word in labels) else "mention"}


def parse_day(value):
    try:
        target = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise FetchError("Choose a valid publication date.") from exc
    if value != target.isoformat() or target > datetime.now(BEIJING).date():
        raise FetchError("Choose today or an earlier publication date.")
    return target


def read_day(value, get=http_get):
    target = parse_day(value)

    def xml(url):
        status, _, raw = get(url, {"Accept": "application/xml, text/xml"}, limit=8 * 1024 * 1024)
        if status != 200:
            raise FetchError(f"36Kr sitemap returned HTTP {status}.")
        return sitemap_rows(raw)

    check_robots(get, SITEMAP)
    kind, entries = xml(SITEMAP)
    if kind == "sitemapindex":
        links = []
        for link, modified, _, _ in entries:
            try:
                parsed = urlsplit(link or "")
            except ValueError:
                continue
            if parsed.scheme == "https" and parsed.netloc == "www.36kr.com" and parsed.path.endswith(".xml"):
                links.append((link, day_of(modified)))
        links.sort(key=lambda pair: (pair[1] != target, not bool(pair[1] and pair[1] > target), pair[1] or date.max))
        entries = []
        selected = [url for url, _ in links[:MAX_INDEXES]]
        if selected:
            check_robots(get, *selected)
        for url in selected:
            child_kind, child_entries = xml(url)
            if child_kind == "urlset":
                entries.extend(child_entries)

    found, candidates = {}, {}
    for link, modified, published, title in entries:
        url = canonical_url(link or "")
        if not url:
            continue
        if day_of(published) == target and title:
            row = make_row(url, title, "", published, target)
            if row:
                found[url] = row
        elif not published and day_of(modified) == target or day_of(published) == target:
            candidates[url] = None
    urls = [url for url in candidates if url not in found][:MAX_ARTICLES]
    failures = 0
    if urls:
        check_robots(get, *urls)
    for url in urls:
        try:
            status, _, raw = get(url, {"Accept": "text/html"}, limit=1_500_000)
        except FetchError:
            failures += 1
            break
        if status == 200:
            row = article_row(url, raw, target)
            if row:
                found[url] = row
        else:
            failures += 1
    return list(found.values()), failures
