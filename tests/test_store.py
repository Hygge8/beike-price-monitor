"""使用独立临时数据库核对调价、投递、统计及重启恢复。"""

import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from monitor.model import BEIJING, Listing, Settings, is_day
from monitor.store import Store

_MORNING = datetime(2025, 6, 2, 7, 30, tzinfo=BEIJING)
_START = _MORNING.timestamp()


def _item(price=2_200_000, seconds=0, *, number="100", old=None, **kwargs):
    when = _MORNING + timedelta(seconds=seconds)
    values = dict(city="合肥市", listing_id=number, price_yuan=price)
    if old is None:
        values["observed_at"] = when
    else:
        values.update(old_yuan=old, changed_at=when)
    values.update(kwargs)
    return Listing(**values)


class ModelTests(unittest.TestCase):
    def test_day_boundaries_in_beijing(self):
        for hour, minute, second, expected in (
            (0, 0, 0, False), (7, 29, 59, False), (7, 30, 0, True),
            (23, 29, 59, True), (23, 30, 0, False), (23, 59, 59, False),
        ):
            when = _MORNING.replace(hour=hour, minute=minute, second=second)
            with self.subTest(when=when):
                self.assertIs(is_day(when.timestamp()), expected)

    def test_price_and_time_validation(self):
        self.assertEqual(_item().city, "合肥")
        self.assertEqual(_item(observed_at="2025-06-01T23:30:00Z").stamp, _START)
        for invalid in (
            {"price_yuan": 0}, {"price_yuan": 600000.5}, {"price_yuan": "600000"},
            {"observed_at": None}, {"observed_at": "2025-06-02T07:30:00"},
            {"observed_at": _START}, {"old_yuan": 2_500_000},
            {"changed_at": _MORNING + timedelta(seconds=1)},
            {"url": "https://ke.com.example.org/ershoufang/100.html"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                _item(**invalid)


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cfg = Settings(
            data=Path(folder.name), city="合肥",
            webhook="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=offline",
            ding_url="https://oapi.dingtalk.com/robot/send?access_token=offline",
        )
        self.store = Store(self.cfg)

    def test_inclusive_new_price_limits_and_crossing_into_range(self):
        events = [_item(price, number=str(i), old=price + 1)
                  for i, price in enumerate((599_999, 600_000, 99_990_000, 99_990_001))]
        result = self.store.ingest(events, "feed")
        self.assertEqual(result["drops"], 2)
        alerted = self.store.alerts(1, "", "pending")["items"]
        self.assertEqual({r["price_yuan"] for r in alerted}, {600_000, 99_990_000})
        self.store.ingest([_item(100_000_000, number="5")], "file")
        result = self.store.ingest([_item(99_000_000, 1, number="5")], "file")
        self.assertEqual(result["drops"], 1)

    def test_first_snapshot_same_price_rise_and_second_drop(self):
        result = self.store.ingest([_item(), _item(), _item(seconds=1)], "file")
        self.assertEqual(result["drops"], 0)
        self.assertEqual(self.store.summary()["total"], 1)
        snapshots = [_item(2_100_000, 2), _item(2_300_000, 3), _item(2_100_000, 4)]
        self.assertEqual(self.store.ingest(snapshots, "file")["drops"], 2)
        self.assertEqual(self.store.ingest(snapshots, "file")["drops"], 0)
        rows = self.store.alerts(1, "", "pending")["items"]
        self.assertEqual([row["old_yuan"] for row in rows], [2_300_000, 2_200_000])
        self.assertTrue(all(row["changed_at"] is None for row in rows))

    def test_out_of_order_snapshot_and_replayed_explicit_event(self):
        self.store.ingest([_item(2_000_000, 5)], "feed")
        self.assertEqual(self.store.ingest([_item(1_800_000, 3)], "feed")["drops"], 0)
        late = _item(2_100_000, 2, old=2_200_000)
        self.assertEqual(self.store.ingest([late], "feed")["drops"], 1)
        self.store = Store(self.cfg)
        self.assertEqual(self.store.ingest([late], "feed")["drops"], 0)
        self.assertEqual(self.store.ingest([_item(1_900_000, 6)], "feed")["drops"], 1)
        rows = self.store.alerts(1, "", "pending")["items"]
        self.assertEqual([r["old_yuan"] for r in rows], [2_000_000, 2_200_000])

    def test_city_separation_and_district_metadata(self):
        other = Store(replace(self.cfg, city="南京"))
        both = [_item(), _item(1_600_000, city="南京")]
        for database in (self.store, other):
            result = database.ingest(both, "feed", cursor=database.cfg.city)
            self.assertEqual((result["updated"], result["skipped"]), (1, 1))
            self.assertEqual(database.summary()["total"], 1)
        self.assertEqual(self.store.cursor(), "合肥")
        self.assertEqual(other.cursor(), "南京")
        district = Store(replace(self.cfg, districts=("蜀山区",)))
        self.assertEqual(district.cursor(), "")
        baseline = [_item(number="2", district="蜀山区", title="示例小区"),
                    _item(number="3", district="包河区")]
        self.assertEqual(district.ingest(baseline, "file")["skipped"], 1)
        district.ingest([_item(2_000_000, 3, number="2")], "feed")
        self.assertEqual(district.alerts(1, "蜀山区示例小区", "pending")["count"], 1)
        self.assertEqual(other.alerts(1, "", "pending")["count"], 0)

    def test_transaction_rolls_back_alert_listing_and_cursor(self):
        self.store.ingest([_item()], "feed", cursor="第一页")
        with self.assertRaises(ValueError):
            self.store.ingest([
                _item(2_000_000, 1), _item(number="200"),
                _item(1_900_000, 1),
            ], "feed", cursor="第二页")
        self.assertEqual(self.store.cursor(), "第一页")
        self.assertEqual(self.store.summary()["total"], 1)
        self.assertEqual(self.store.summary()["pending"], 0)
        self.store.ingest([_item(2_100_000, 2)], "feed")
        self.assertEqual(self.store.alerts(1, "", "pending")["items"][0]["old_yuan"], 2_200_000)

    def test_independent_delivery_retry_and_completion(self):
        self.store.ingest([_item(old=2_300_000)], "feed", received_at=_START + 1)
        wx, _ = self.store.reserve("wx", _START + 2)
        ding, _ = self.store.reserve("ding", _START + 2)
        self.assertEqual(len(wx), 1)
        self.assertEqual(wx, ding)
        self.store.finish("wx", wx, _START + 3)
        self.store.finish("ding", ding, _START + 4, "暂时限流")
        self.store = Store(self.cfg)
        summary = self.store.summary(_START + 5)
        self.assertEqual((summary["pending"], summary["accepted"]), (1, 0))
        row = self.store.alerts(1, "", "pending")["items"][0]
        self.assertEqual(row["wx_at"], _START + 3)
        self.assertEqual(row["ding_error"], "暂时限流")
        self.assertIsNone(row["sent_at"])
        paused, wait = self.store.reserve("ding", _START + 5)
        self.assertFalse(paused)
        self.assertGreater(wait, 0)
        self.assertFalse(self.store.reserve("wx", _START + 10)[0])
        retry, _ = self.store.reserve("ding", _START + 10)
        self.assertEqual(retry[0]["attempts"], 1)
        self.store.finish("ding", retry, _START + 26)
        summary = self.store.summary(_START + 30)
        self.assertEqual((summary["pending"], summary["accepted"], summary["on_time"]), (0, 1, 0))
        row = self.store.alerts(1, "", "late")["items"][0]
        self.assertEqual(row["sent_at"], _START + 26)
        self.assertFalse(row["ding_error"])

    def test_only_known_daytime_events_qualify_for_25_seconds(self):
        store = Store(replace(self.cfg, ding_url=""))
        store.ingest([
            _item(old=2_300_000, number="1"),
            _item(old=2_300_000, seconds=-1, number="2"),
            _item(number="3"), _item(2_100_000, 1, number="3"),
        ], "feed", received_at=_START + 2)
        rows, _ = store.reserve("wx", _START + 3)
        self.assertEqual(len(rows), 3)
        store.finish("wx", rows, _START + 25)
        stats = store.summary(_START + 30)
        self.assertEqual((stats["today"], stats["accepted"]), (3, 3))
        self.assertEqual((stats["measured"], stats["on_time"]), (1, 1))
        self.assertEqual(store.alerts(1, "", "late")["count"], 0)
        next_midnight = _MORNING.replace(hour=0, minute=0) + timedelta(days=1)
        self.assertEqual(store.summary(next_midnight.timestamp())["today"], 0)

    def test_no_channel_never_claims_delivery(self):
        store = Store(replace(self.cfg, webhook="", ding_url=""))
        store.ingest([_item(old=2_300_000)], "feed", received_at=_START)
        stats = store.summary(_START + 30)
        self.assertEqual(stats["today"], 1)
        self.assertEqual((stats["accepted"], stats["measured"], stats["pending"]), (0, 0, 0))
        self.assertEqual(store.alerts(1, "", "late")["count"], 0)
