"""使用临时文件和本地模拟响应验证增量接口与网页快照。"""

import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from monitor.model import BEIJING, Settings
from monitor.sources import import_file, parse_page, pull, read_authorized_page
from monitor.store import Store

_WHEN = datetime(2025, 6, 2, 9, tzinfo=BEIJING).timestamp()
_URL = "https://m.ke.com/hf/ershoufang/"
_PAGE = """
<title>【合肥二手房】贝壳找房</title>
<a href="/hf/ershoufang/">更多二手房</a>
<div class="kem__house-tile-ershou" data-id="123">
  <div class="house-desc">三室一厅/90平米/南/测试小区</div>
  <span class="price-total">220万</span>
  <span>24444元/平米</span>
</div>
"""
_ITEM = {
    "city": "合肥", "listing_id": "123", "price_yuan": 2_200_000,
    "observed_at": "2025-06-02T09:00:00+08:00",
}


class FeedTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Settings(
            data=Path(folder.name), city="合肥",
            feed_url="https://feed.example.org/changes?version=2", feed_token="offline-test",
        )
        self.store = Store(self.cfg)

    def test_paginated_pull_persists_cursor_across_restart(self):
        requests = []
        responses = iter((
            {"items": [_ITEM], "next_cursor": "第一页+/", "has_more": True},
            {"items": [dict(_ITEM, price_yuan=2_100_000, observed_at="2025-06-02T09:00:02+08:00")],
             "next_cursor": "第二页", "has_more": False},
            {"items": [], "next_cursor": "第二页"},
        ))

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=next(responses))

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            self.assertIs(pull(self.store, client), True)
            self.store = Store(self.cfg)
            self.assertEqual(self.store.cursor(), "第一页+/")
            self.assertIs(pull(self.store, client), False)
            self.assertIs(pull(self.store, client), False)
        self.assertEqual([r.url.params["cursor"] for r in requests], ["", "第一页+/", "第二页"])
        for request in requests:
            self.assertEqual(request.url.params["version"], "2")
            self.assertEqual(request.url.params["city"], "合肥")
            self.assertEqual(request.url.params["limit"], "5000")
            self.assertEqual(request.headers["Authorization"], "Bearer offline-test")
            self.assertNotIn("offline-test", str(request.url))
        self.assertEqual(self.store.alerts(1, "", "")["count"], 1)
        self.assertEqual(self.store.cursor(), "第二页")
        self.assertNotIn("第二页", self.store.summary()["meta"].values())
        self.assertEqual(Store(replace(self.cfg, feed_url="https://feed.example.org/new")).cursor(), "")

    def test_invalid_page_never_advances_cursor_or_partially_writes(self):
        self.store.ingest([], "feed", cursor="已读")
        for page in (
            {"next_cursor": "", "items": []},
            {"next_cursor": "已读", "items": [_ITEM]},
            {"next_cursor": "已读", "items": [], "has_more": True},
            {"next_cursor": "新进度", "items": [_ITEM, dict(_ITEM, price_yuan=0)]},
            {"next_cursor": "新进度", "items": [_ITEM, dict(_ITEM, price_yuan=1_900_000)]},
            {"next_cursor": "新进度", "items": [_ITEM], "has_more": "false"},
            {"items": [_ITEM]},
        ):
            with self.subTest(page=page), httpx.Client(
                transport=httpx.MockTransport(lambda request: httpx.Response(200, json=page))
            ) as client:
                with self.assertRaises(ValueError):
                    pull(self.store, client)
                self.assertEqual(self.store.cursor(), "已读")
                self.assertEqual(self.store.summary()["total"], 0)

    def test_http_failures_and_redirects_leave_cursor_untouched(self):
        self.store.ingest([], "feed", cursor="已读")
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(302, headers={"Location": "https://other.example.org"})
            if len(calls) == 2:
                return httpx.Response(503)
            raise httpx.ReadTimeout("模拟超时")

        with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            for error in (httpx.HTTPStatusError, httpx.HTTPStatusError, httpx.ReadTimeout):
                with self.assertRaises(error):
                    pull(self.store, client)
                self.assertEqual(self.store.cursor(), "已读")
        self.assertEqual([r.url.host for r in calls], ["feed.example.org"] * 3)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(Settings(data=self.root, city="合肥", list_pages=(_URL,)))

    def test_hefei_mobile_total_price_link_and_local_time(self):
        row, = parse_page(_PAGE, "合肥", _WHEN)
        self.assertEqual(row.listing_id, "123")
        self.assertEqual(row.price_yuan, 2_200_000)
        self.assertIn("测试小区", row.title)
        self.assertEqual(row.url, _URL + "123.html")
        self.assertIsNone(row.changed_at)
        self.assertEqual(row.observed_at.timestamp(), _WHEN)
        self.assertEqual(row.observed_at.tzinfo, BEIJING)
        repeated = _PAGE.replace("220万", "<span>219.0001</span>万元")
        same, = parse_page(repeated + repeated, "合肥", _WHEN, _URL)
        self.assertEqual(same.price_yuan, 2_190_001)

    def test_desktop_snapshot_removes_tracking_query(self):
        html = """
        <title>合肥二手房列表</title>
        <ul class="sellListContent"><li class="clear">
          <a href="/ershoufang/123.html?tracking=1">详情</a>
          <div class="positionInfo"><a>示例小区</a></div>
          <div class="totalPrice"><span>199.5</span>万</div>
        </li></ul>"""
        row, = parse_page(html, "合肥", _WHEN, "https://hf.ke.com/ershoufang/")
        self.assertEqual(row.url, "https://hf.ke.com/ershoufang/123.html")
        self.assertEqual((row.listing_id, row.title, row.price_yuan), ("123", "示例小区", 1_995_000))

    def test_reject_wrong_city_challenge_missing_total_and_conflict(self):
        for html in (
            _PAGE.replace("合肥", "南京"), "<title>安全验证</title>",
            _PAGE.replace("220万", "220元/平米"), _PAGE.replace('data-id="123"', ""),
            _PAGE + _PAGE.replace("220万", "218万"),
        ):
            with self.subTest(html=html), self.assertRaises(ValueError):
                parse_page(html, "合肥", _WHEN)

    def test_two_local_html_snapshots_generate_one_drop(self):
        path = self.root / "合肥列表.html"
        path.write_text(_PAGE, encoding="utf-8-sig")
        self.assertEqual(import_file(self.store, path, _WHEN)["drops"], 0)
        path.write_text(_PAGE.replace("220万", "218.5万"), encoding="utf-8")
        self.assertEqual(import_file(self.store, path, _WHEN + 10)["drops"], 1)
        self.assertEqual(import_file(self.store, path, _WHEN + 20)["drops"], 0)
        row, = self.store.alerts(1, "", "")["items"]
        self.assertEqual((row["old_yuan"], row["price_yuan"]), (2_200_000, 2_185_000))
        self.assertIsNone(row["changed_at"])

    def test_authorized_list_uses_no_cookies_and_does_not_follow_redirect(self):
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                return httpx.Response(200, text=_PAGE, headers={"set-cookie": "test=1"})
            return httpx.Response(302, headers={"location": "https://other.example.org"})

        with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            client.cookies.set("prior", "1")
            result = read_authorized_page(self.store, client, _URL)
            self.assertEqual(result["updated"], 1)
            with self.assertRaises(httpx.HTTPStatusError):
                read_authorized_page(self.store, client, _URL)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("cookie" not in r.headers and str(r.url) == _URL for r in calls))

    def test_invalid_last_csv_record_rolls_back_prior_rows(self):
        path = self.root / "失败批次.csv"
        path.write_text(
            "房源编号,城市,总价万元,采集时间\n"
            "001,合肥,220,2025-06-02 09:00:00\n"
            "001,合肥,218,2025-06-02 09:01:00\n"
            "002,合肥,金额错误,2025-06-02 09:02:00\n",
            encoding="utf-8-sig",
        )
        with self.assertRaisesRegex(ValueError, "第4行"):
            import_file(self.store, path, _WHEN)
        self.assertEqual(self.store.summary()["total"], 0)
        self.assertEqual(self.store.alerts(1, "", "")["count"], 0)
