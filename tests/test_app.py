"""本机接口集成测试，配置和数据库均在临时目录，机器人只接收模拟请求。"""

import json
import unittest
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from monitor.app import create_app
from monitor.model import Settings
from monitor.runtime import deliver

_PANEL = {"X-Local-Panel": "1"}
_OPTIONS = {
    "city": "合肥市", "wx": True, "ding": True,
    "webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=mock-wx-key",
    "ding_url": "https://oapi.dingtalk.com/robot/send?access_token=mock-ding-key",
    "ding_secret": "SECmock-signature",
}
_ITEM = {
    "city": "合肥", "district": "蜀山区", "listing_id": "120",
    "title": "示例小区", "changed_at": "2025-06-02T10:00:00+08:00",
    "old_yuan": 2_300_000, "price_yuan": 2_200_000,
}
_START = datetime.fromisoformat(_ITEM["changed_at"]).timestamp()


class AppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(Settings, "load", side_effect=AssertionError("测试禁止读取本机配置")))
        self.cfg = Settings(
            data=Path(folder.name), city="合肥",
            feed_url="https://feed.example.org/changes", feed_token="mock-feed-key",
        )
        self.stack = await self.enterAsyncContext(AsyncExitStack())
        await self._restart()
        pair = await self.client.post("/api/pair", headers=_PANEL)
        self.assertEqual(pair.status_code, 200)
        self.token = pair.json()["token"]
        self.assertGreaterEqual(len(self.token), 24)
        self.auth = {"Authorization": "Bearer " + self.token}

    async def _restart(self):
        await self.stack.aclose()
        self.app = create_app(self.cfg, workers=False)
        await self.stack.enter_async_context(self.app.router.lifespan_context(self.app))
        self.client = await self.stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://127.0.0.1", trust_env=False,
        ))
        self.assertFalse(self.app.state.runtime.jobs)

    def _redacted(self, response):
        for secret in (self.token, "mock-wx-key", "mock-ding-key", "SECmock-signature", "mock-feed-key"):
            self.assertNotIn(secret, response.text)

    async def _dashboard(self, **params):
        response = await self.client.get("/api/dashboard", params=params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self._redacted(response)
        return response.json()

    async def _save(self, **options):
        response = await self.client.post("/api/settings", json={**_OPTIONS, **options}, headers=_PANEL)
        self.assertEqual(response.status_code, 200)
        self._redacted(response)

    async def _push(self, items):
        response = await self.client.post("/api/ingest", headers=self.auth, json={"items": items})
        self.assertEqual(response.status_code, 200)
        self._redacted(response)
        return response.json()

    async def test_overview_is_read_only_and_contains_no_private_details(self):
        await self._save()
        await self._push([_ITEM])
        for resource in ("", "overview.js", "style.css", "logo.svg", "skyline.svg", "empty.svg"):
            self.assertEqual((await self.client.get("/overview/"+resource)).status_code, 200)
        url = "/overview/api/summary"
        res = await self.client.get(url)
        self._redacted(res)
        data = res.json()
        self.assertEqual(set(data), {
            "city","day","total","today","accepted","pending","measured","on_time","now",
            "checked","automatic","warning","notifications","hourly"
        })
        self.assertEqual((data["total"],len(data["hourly"]), data["hourly"][-1]),(1,24,1))
        self.assertNotIn(_ITEM["title"],res.text)
        self.assertEqual((await self.client.post(url,headers=_PANEL,json={})).status_code,405)
        for resource in ("api/settings","api/pair","api/dashboard","api/ingest","index.html","app.js"):
            self.assertEqual((await self.client.get("/overview/"+resource)).status_code,404)

    async def test_local_panel_and_token_protection(self):
        self.assertTrue((await self.client.get("/health")).json()["ok"])
        for headers in ({}, {**_PANEL, "Sec-Fetch-Site": "cross-site"}):
            for route in ("/api/pair", "/api/settings", "/api/import/csv"):
                response = await self.client.post(route, headers=headers, json=_OPTIONS)
                self.assertEqual(response.status_code, 403)
                self._redacted(response)
        for headers in ({}, _PANEL, {"Authorization": "Bearer invalid"}):
            response = await self.client.post("/api/ingest", headers=headers, json={"items": [_ITEM]})
            self.assertEqual(response.status_code, 401)
            self._redacted(response)
        self.assertEqual((await self._dashboard())["summary"]["total"], 0)
        self.assertEqual((await self._push([_ITEM]))["drops"], 1)
        self.assertEqual((await self._push([_ITEM]))["drops"], 0)

    async def test_invalid_config_and_input_never_echo_private_data(self):
        for data in (dict(_OPTIONS, webhook="https://example.org/mock-wx-key"),
                     dict(_OPTIONS, city="SECmock-signature"), dict(_OPTIONS, ding_url="mock-ding-key")):
            response = await self.client.post("/api/settings", headers=_PANEL, json=data)
            self.assertEqual(response.status_code, 422)
            self._redacted(response)
        invalid = dict(_ITEM, price_yuan=self.token)
        response = await self.client.post("/api/ingest", headers=self.auth, json={"items": [_ITEM, invalid]})
        self.assertEqual(response.status_code, 422)
        self._redacted(response)
        self.assertEqual((await self._dashboard())["summary"]["total"], 0)

    async def test_settings_restart_and_city_switch(self):
        await self._save()
        await self._push([_ITEM])
        await self._restart()
        pair = await self.client.post("/api/pair", headers=_PANEL)
        self.assertEqual(pair.json()["token"], self.token)
        self.assertEqual(pair.headers["cache-control"], "no-store")
        data = await self._dashboard(state="pending")
        self.assertEqual(data["count"], 1)
        summary = data["summary"]
        self.assertEqual(summary["city"], "合肥")
        self.assertTrue(summary["webhook"] and summary["ding"] and summary["signed"])
        await self._save(city="南京", webhook="", ding_url="", ding_secret="")
        self.assertEqual((await self._dashboard())["summary"]["total"], 0)
        mismatch = await self.client.post("/api/ingest", headers=self.auth, json={"items": [_ITEM]})
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual((await self._push([dict(_ITEM, city="南京")]))["drops"], 1)
        await self._save(wx=False, ding=True, clear_secret=True, webhook="", ding_url="", ding_secret="")
        await self._restart()
        data = await self._dashboard()
        self.assertEqual(data["items"][0]["city"], "合肥")
        self.assertFalse(data["summary"]["webhook"])
        self.assertTrue(data["summary"]["ding"])
        self.assertFalse(data["summary"]["signed"])

    async def test_pagination_and_listing_search(self):
        await self._save()
        items = [dict(_ITEM, listing_id=str(i), title="滨湖小区" if i == 21 else "示例小区")
                 for i in range(1, 22)]
        await self._push(items)
        for state in ("listings", "pending"):
            page = await self._dashboard(state=state, page=2)
            self.assertEqual((page["count"], len(page["items"])), (21, 1))
            match = await self._dashboard(state=state, q="滨湖")
            self.assertEqual([item["listing_id"] for item in match["items"]], ["21"])
        self.assertEqual((await self._dashboard(state="sent"))["count"], 0)
        for params in ({"page": 0}, {"state": "unknown"}, {"q": "房" * 101}):
            self.assertEqual((await self.client.get("/api/dashboard", params=params)).status_code, 422)

    async def test_csv_and_web_snapshot_uploads(self):
        csv = "房源编号,城市,总价万元,采集时间\n120,合肥,220,2025-06-02 10:00:00\n"
        response = await self.client.post("/api/import/csv", headers=_PANEL, content=csv.encode("utf-8-sig"))
        self.assertEqual(response.json()["updated"], 1)
        html = (
            '<title>合肥二手房</title><div class="kem__house-tile-ershou" data-id="120">'
            '<div class="house-desc">桂花园</div><span class="price-total">208万</span></div>'
        ).encode()
        missing_time = await self.client.post("/api/import/html", headers=_PANEL, content=html)
        self.assertEqual(missing_time.status_code, 422)
        headers = {**_PANEL, "X-File-Time": str(int((_START + 60) * 1000))}
        response = await self.client.post("/api/import/html", headers=headers, content=html)
        self.assertEqual(response.json()["drops"], 1)
        row, = (await self._dashboard(q="桂花园"))["items"]
        self.assertEqual((row["old_yuan"], row["price_yuan"]), (2_200_000, 2_080_000))
        self.assertIsNone(row["changed_at"])
        failed = csv.replace("120,", "121,") + "122,合肥,金额有误,2025-06-02 10:00:00\n"
        response = await self.client.post("/api/import/csv", headers=_PANEL, content=failed.encode())
        self.assertEqual(response.status_code, 422)
        self.assertEqual((await self._dashboard(state="listings"))["count"], 1)

    async def test_dual_delivery_failures_restart_and_recovery(self):
        await self._save()
        await self._push([_ITEM])
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                raise httpx.ReadTimeout(str(request.url))
            if len(calls) == 2:
                return httpx.Response(200, json={"errcode": 310000, "errmsg": str(request.url)})
            return httpx.Response(200, json={"errcode": 0})

        with httpx.Client(transport=httpx.MockTransport(handler), trust_env=False) as mock:
            store = self.app.state.runtime.store
            for channel in ("wx", "ding"):
                deliver(store, channel, mock, now=lambda: _START + 1)
            row, = (await self._dashboard(state="pending"))["items"]
            self.assertTrue(row["wx_error"] and row["ding_error"])
            await self._restart()
            store = self.app.state.runtime.store
            for channel in ("wx", "ding"):
                deliver(store, channel, mock, now=lambda: _START + 2)
            self.assertEqual(len(calls), 2)
            deliver(store, "wx", mock, now=lambda: _START + 6)
            row, = (await self._dashboard(state="pending"))["items"]
            self.assertEqual(row["wx_at"], _START + 6)
            self.assertIsNone(row["ding_at"])
            deliver(store, "ding", mock, now=lambda: _START + 9)
            deliver(store, "wx", mock, now=lambda: _START + 15)
            deliver(store, "ding", mock, now=lambda: _START + 15)
        self.assertEqual(len(calls), 4)
        self.assertEqual([request.url.host for request in calls],
                         ["qyapi.weixin.qq.com", "oapi.dingtalk.com"] * 2)
        self.assertIn("sign", calls[3].url.params)
        for request in calls:
            self.assertIn("二手房降价", str(json.loads(request.content)))
        row, = (await self._dashboard(state="sent"))["items"]
        self.assertEqual(row["sent_at"], _START + 9)
        self.assertFalse(row["wx_error"] or row["ding_error"])
        self.assertEqual((await self._dashboard(state="pending"))["count"], 0)
