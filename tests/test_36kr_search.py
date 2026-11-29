import json, unittest
from urllib.parse import parse_qs, urlsplit
from src.news_36kr_search import SEARCH_URL, search_day


class SearchDayTests(unittest.TestCase):
    def test_only_verified_publisher_date_reaches_results(self):
        def get(url, headers, *, limit):
            if url.startswith(SEARCH_URL):
                self.assertEqual(headers["X-Subscription-Token"], "test-key")
                self.assertEqual(parse_qs(urlsplit(url).query)["freshness"], ["2026-11-19to2026-11-21"])
                hits = [{"url": url} for url in (
                    "https://eu.36kr.com/zh/p/1?ref=search",
                    "https://www.36kr.com/p/2",
                    "https://other.example/p/3")]
                return 200, {}, json.dumps({"web": {"results": hits}}).encode()
            if url.endswith("/robots.txt"):
                return 200, {}, b"User-agent: *\nAllow: /"
            self.assertIn(url, ("https://eu.36kr.com/zh/p/1", "https://www.36kr.com/p/2"))
            day = "20" if url.endswith("/1") else "21"
            raw = f'<meta property="og:title" content="人形机器人"><meta property="article:published_time" content="2026-11-{day}T00:30:00+08:00">'
            return 200, {}, raw.encode()

        result = search_day("2026-11-20", "test-key", get)
        self.assertEqual([r["url"] for r in result["rows"]], ["https://eu.36kr.com/zh/p/1"])
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["unmatched"], 1)
