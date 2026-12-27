"""仅用本地模拟接口验证企业微信通知。"""

import json
import unittest

import httpx

from monitor.wecom import DeliveryError, build_batch, send, validate_webhook

_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test-only_012"
_ROW = {
    "listing_id": "123",
    "city": "上海",
    "district": "浦东",
    "title": "测试小区",
    "url": "https://sh.ke.com/ershoufang/123.html",
    "old_yuan": 2_000_000,
    "price_yuan": 1_995_000,
    "changed_at": 0.0,
    "received_at": 60.0,
}


class WecomBatchTests(unittest.TestCase):
    def test_validate_webhook(self):
        self.assertIsNone(validate_webhook(_URL))
        for url in (
            "",
            _URL.replace("https:", "http:"),
            _URL.replace("qq.com", "qq.com.example.org"),
            _URL.replace("qq.com", "qq.com@example.org"),
            _URL.replace("send?", "send/?"),
            _URL.split("=")[0] + "=",
            _URL + "&key=second",
            _URL + "\n",
            _URL + "#fragment",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_webhook(url)

    def test_batch_content(self):
        payload, count = build_batch([
            _ROW,
            dict(_ROW, listing_id="456", price_yuan=1_999_999, changed_at=None, url=""),
        ])
        self.assertEqual(count, 2)
        self.assertEqual(payload["msgtype"], "markdown")
        content = payload["markdown"]["content"]
        for expected in (
            "北京时间", "上海 浦东 测试小区", "[编号 123](https://sh.ke.com/ershoufang/123.html)",
            "200 → 199.5 万元，降 0.5 万元（0.25%）", "调价时间 1970-01-01 08:00:00",
            "编号 456", "降 0.0001 万元（不足 0.01%）", "发现时间 1970-01-01 08:01:00",
        ):
            self.assertIn(expected, content)
        self.assertNotIn("]()", content)

    def test_split_by_bytes_without_partial_entries(self):
        self.assertEqual(build_batch([]), ({}, 0))
        rows = [dict(_ROW, listing_id=str(i), title="房🏡" * 80, url="") for i in range(80)]
        batches = 0
        while rows:
            payload, count = build_batch(rows)
            self.assertGreater(count, 0)
            self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False).encode()), 4000)
            content = payload["markdown"]["content"]
            self.assertEqual(content.count("调价时间"), count)
            for row in rows[:count]:
                self.assertIn("编号 " + row["listing_id"] + "\n", content)
            rows = rows[count:]
            batches += 1
        self.assertGreater(batches, 1)

    def test_untrusted_labels_and_links(self):
        for url in ("https://ke.com.example.org/x", "https://sh.ke.com/x)[外链](https://example.org)"):
            row = dict(_ROW, title="**\n[假](https://example.org) <@all>\u202e", url=url)
            content = build_batch([row])[0]["markdown"]["content"]
            for marker in ("[", "https://", "<@all>", "\u202e"):
                self.assertNotIn(marker, content)
            self.assertIn("编号 123", content)

    def test_link_preserves_identifier_and_encodes_chinese(self):
        row = dict(_ROW, listing_id="sh_123", url="https://sh.ke.com/ershoufang/123.html?city=上海")
        content = build_batch([row])[0]["markdown"]["content"]
        self.assertIn("[编号 sh_123](https://sh.ke.com/ershoufang/123.html?city=%E4%B8%8A%E6%B5%B7)", content)


class WecomDeliveryTests(unittest.TestCase):
    def test_accepted_only_on_numeric_zero(self):
        payload, _ = build_batch([_ROW])

        def respond(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), _URL)
            self.assertEqual(json.loads(request.content), payload)
            return httpx.Response(200, json={"errcode": 0})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertIsNone(send(client, _URL, payload))

    def test_failure_never_exposes_key_or_response(self):
        def timeout(request):
            raise httpx.ReadTimeout(str(request.url))

        for response in (
            httpx.Response(200, json={"errcode": 45009, "errmsg": _URL}),
            httpx.Response(200, json={"errcode": False}),
            httpx.Response(200, json={"errcode": "0"}),
            httpx.Response(200, json={}),
            httpx.Response(200, json=[]),
            httpx.Response(200, text=_URL),
            httpx.Response(503, json={"errcode": 0}),
            httpx.Response(302, headers={"Location": "https://example.org"}),
            None,
        ):
            handler = timeout if response is None else lambda request: response
            with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
                with self.assertRaises(DeliveryError) as error:
                    send(client, _URL, {})
                self.assertNotIn("test-only", str(error.exception))
                self.assertIsNone(error.exception.__context__)

    def test_reject_invalid_webhook_before_sending(self):
        requests = []

        def unexpected(request):
            requests.append(request)
            return httpx.Response(200, json={"errcode": 0})

        with httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
            with self.assertRaises(DeliveryError):
                send(client, "https://example.org", {})
        self.assertEqual(requests, [])
