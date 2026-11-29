"""Find 36Kr articles with Brave and verify dates against publisher pages."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import re
from urllib.parse import urlencode, urlsplit

from .news_36kr import FetchError, check_robots, http_get
from .news_36kr_archive import article_row, make_row, parse_day

SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
ARTICLE_HOSTS = {"36kr.com", "www.36kr.com", "eu.36kr.com"}
SEARCH_TOPICS = ("具身智能", "人形机器人", "灵巧手")


def article_link(value):
    try:
        link = urlsplit(value or "")
    except ValueError:
        return None
    if link.scheme != "https" or link.netloc not in ARTICLE_HOSTS:
        return None
    match = re.fullmatch(r"/(?:zh/)?p/(\d+)/?", link.path)
    if match:
        return match[1], f"https://{link.netloc if link.netloc == 'eu.36kr.com' else 'www.36kr.com'}/{('zh/' if link.netloc == 'eu.36kr.com' else '')}p/{match[1]}"
    return None


def initial_article(raw, url, target):
    match = re.search(rb"window\.initialState\s*=\s*", raw)
    if not match:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(raw[match.end():].decode("utf-8", errors="replace"))
        info = state["articleDetail"]["articleDetailData"]["data"]
        stamp = info["publishTime"]
        if type(stamp) not in (int, float) or stamp <= 0:
            return None
        published = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None
    return make_row(url, info.get("widgetTitle"), str(info.get("summary") or "") + " " +
                    str(info.get("widgetContent") or "")[:20000], published, target)


def search_day(value, key, get=http_get):
    target = parse_day(value)
    candidates = {}
    for topic in SEARCH_TOPICS:
        params = urlencode({"q": f"site:36kr.com {topic}", "count": 8,
                            "freshness": f"{target - timedelta(days=1)}to{target + timedelta(days=1)}"})
        try:
            status, _, raw = get(f"{SEARCH_URL}?{params}", {"Accept": "application/json",
                                 "X-Subscription-Token": key}, limit=1024 * 1024)
            if status != 200:
                raise FetchError(f"HTTP {status}")
            payload = json.loads(raw)
            results = payload.get("web", {}).get("results", [])
        except (FetchError, ValueError, AttributeError) as exc:
            # Keep provider exception details and credential-bearing requests out of the UI.
            code = re.search(r"HTTP (\d{3})", str(exc))
            suffix = f" (HTTP {code[1]})" if code else ""
            raise FetchError(f"Brave Search request failed{suffix}. Check Render logs, the API key and account credits.") from None
        for item in results:
            link = article_link(item.get("url")) if isinstance(item, dict) else None
            if link:
                candidates.setdefault(link[0], [])
                if link[1] not in candidates[link[0]]:
                    candidates[link[0]].append(link[1])

    groups = defaultdict(list)
    for links in candidates.values():
        for url in links:
            groups[urlsplit(url).netloc].append(url)
    allowed = set()
    for host, urls in groups.items():
        try:
            check_robots(get, *urls, robots_url=f"https://{host}/robots.txt")
        except FetchError:
            continue
        allowed.update(urls)

    def verify(links):
        for url in links:
            if url not in allowed:
                continue
            try:
                status, _, raw = get(url, {"Accept": "text/html"}, limit=2_500_000)
            except FetchError:
                continue
            if status == 200:
                row = initial_article(raw, url, target) or article_row(url, raw, target)
                if row:
                    return row
        return None

    batch = list(candidates.values())[:12]
    with ThreadPoolExecutor(max_workers=4) as executor:
        rows = list(executor.map(verify, batch))
    verified = [row for row in rows if row]
    return {"source": "brave", "rows": verified, "count": len(verified),
            "checked": len(batch), "unmatched": len(batch) - len(verified)}
