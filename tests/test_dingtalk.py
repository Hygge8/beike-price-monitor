"""钉钉群机器人离线测试。"""

import json
import unittest
from unittest.mock import patch

import httpx

from monitor.dingtalk import build_batch, send, validate_webhook
from monitor.wecom import DeliveryError

_URL = "https://oapi.dingtalk.com/robot/send?access_token=test-only_012"
_ROW = {
    "listing_id": "123",
    "city": "上海",
    "district": "浦东",
    "title": "示例小区",
    "url": "https://sh.ke.com/ershoufang/123.html",
    "old_yuan": 3_000_000,
    "price_yuan": 2_700_000,
    "changed_at": None,
    "received_at": 60.0,
}


class DingTalkTests(unittest.TestCase):
    def test_validate_webhook(self):
        self.assertIsNone(validate_webhook(_URL))
        for url in (
            "", _URL.replace("https:", "http:"), _URL.replace(".com/", ".com.example.org/"),
            _URL.replace(".com/", ".com@example.org/"), _URL.replace("robot/send", "robot/add"),
            _URL.split("=")[0] + "=", _URL + "&sign=x", _URL + "#x", _URL + "\n",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_webhook(url)

    def test_split_and_keyword(self):
        self.assertEqual(build_batch([]), ({}, 0))
        rows = [dict(_ROW, listing_id=str(i), title="小区🏠" * 50) for i in range(80)]
        payload, count = build_batch(rows)
        self.assertTrue(0 < count < len(rows))
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False).encode()), 4000)
        self.assertEqual(payload["msgtype"], "markdown")
        self.assertEqual(payload["markdown"]["title"], "二手房降价")
        text = payload["markdown"]["text"]
        self.assertIn("二手房降价", text)
        self.assertEqual(text.count("发现时间"), count)
        self.assertEqual(text.count("降 30 万元（10.00%）"), count)
        self.assertIn("[编号 0](https://sh.ke.com/ershoufang/123.html)", text)
        self.assertNotIn(f"[编号 {count}]", text)

    def test_signed_and_unsigned_requests(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={"errcode": 0})

        payload, _ = build_batch([_ROW])
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            send(client, _URL, payload)
            with patch("monitor.dingtalk.time.time", return_value=1700000000.125):
                send(client, _URL, payload, "SECtest")
        self.assertEqual(str(requests[0].url), _URL)
        self.assertEqual(str(requests[1].url), _URL + "&timestamp=1700000000125"
                         "&sign=IavoAFxjeRgT2sUSUf1Gr5NPcqz86%2BUd%2BmeNV%2BILgMI%3D")
        for request in requests:
            self.assertEqual(request.method, "POST")
            self.assertEqual(json.loads(request.content), payload)

    def test_no_credentials_in_errors(self):
        def timeout(request):
            raise httpx.ReadTimeout(str(request.url))

        for handler in (
            timeout,
            lambda request: httpx.Response(200, json={"errcode": 310000, "errmsg": _URL}),
            lambda request: httpx.Response(200, json={"errcode": False}),
            lambda request: httpx.Response(200, json={"errcode": "0"}),
            lambda request: httpx.Response(200, json={}),
            lambda request: httpx.Response(503, json={"errcode": 0}),
        ):
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                with self.assertRaises(DeliveryError) as error:
                    send(client, _URL, {}, "SECtest")
                self.assertIn("钉钉", str(error.exception))
                self.assertNotIn("test-only", str(error.exception))
                self.assertNotIn("SECtest", str(error.exception))
                self.assertIsNone(error.exception.__context__)
